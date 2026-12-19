"""Phase 3 tests: in-app notifications, dedup, custom rules, channel hooks, and restore safety."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.main import create_app
from app.services.backup import create_backup, restore_backup
from app.services.web.allowlist import active_db_allowlist
from app.services.web.fetcher import RawResponse, SafeFetcher
from app.services.web.monitors import create_monitor_for_url, run_monitor_task
from app.services.web.notifications import (
    ChannelDeliveryResult,
    NotificationDispatcher,
    NotificationView,
    create_notifications_in_tx,
    list_notification_channels,
    list_notifications,
    upsert_notification_channel,
    upsert_notification_rule,
)
from app.settings import Settings

PUBLIC_IP = "93.184.216.34"


def _make_v4_db(tmp_path: Path) -> Database:
    settings = Settings(data_dir=tmp_path / "v4", insights_enabled=True)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    return db


def _make_fetcher(responses: list[RawResponse], db: Database) -> SafeFetcher:
    queue = list(responses)
    return SafeFetcher(
        allowed_urls=(),
        extra_allowlist_provider=lambda: active_db_allowlist(db),
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _req: queue.pop(0),
    )


def test_monitor_changes_create_in_app_notifications_and_lifecycle_rest(tmp_path: Path) -> None:
    url = "https://example.com/api/status"
    settings = Settings(
        data_dir=tmp_path / "v4-notif",
        insights_enabled=True,
        monitor_scheduler_enabled=False,
    )
    app = create_app(settings=settings)
    responses = [
        RawResponse(200, {"Content-Type": "application/json"}, b'{"ver":"1.0"}'),
        RawResponse(200, {"Content-Type": "application/json"}, b'{"ver":"2.0"}'),
        RawResponse(200, {"Content-Type": "application/json"}, b'{"ver":"3.0"}'),
    ]
    app.state.fetcher = SafeFetcher(
        allowed_urls=(),
        extra_allowlist_provider=lambda: active_db_allowlist(app.state.db),
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _req: responses.pop(0),
    )

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        task_id = client.post(
            "/api/insights/monitors",
            json={
                "url": url,
                "name": "API 版本",
                "mode": "json_api",
                "config": {"json_path": "ver"},
                "authorize_url": True,
            },
        ).json()["task"]["id"]

        # Baseline run emits 0 notifications.
        assert client.post(f"/api/insights/monitors/{task_id}/run").status_code == 200
        assert client.get("/api/insights/notifications/unread-count").json()["unread_count"] == 0

        # Second run emits 1 unread notification with before/after diff.
        assert client.post(f"/api/insights/monitors/{task_id}/run").status_code == 200
        page = client.get("/api/insights/notifications").json()
        assert page["total"] == 1
        assert page["unread_count"] == 1
        item = page["items"][0]
        assert item["is_read"] is False
        assert item["before_text"] == "1.0"
        assert item["after_text"] == "2.0"
        assert item["task_name"] == "API 版本"
        notif_id = item["id"]

        # Mark single notification read.
        patched = client.patch(f"/api/insights/notifications/{notif_id}", json={"is_read": True})
        assert patched.status_code == 200
        assert patched.json()["notification"]["is_read"] is True
        assert client.get("/api/insights/notifications/unread-count").json()["unread_count"] == 0

        # Third run emits another unread notification.
        assert client.post(f"/api/insights/monitors/{task_id}/run").status_code == 200
        assert client.get("/api/insights/notifications/unread-count").json()["unread_count"] == 1
        unread_page = client.get("/api/insights/notifications", params={"unread_only": True}).json()
        assert len(unread_page["items"]) == 1

        # Mark all read and clear read.
        read_all = client.post("/api/insights/notifications/read-all", json={})
        assert read_all.status_code == 200 and read_all.json()["updated"] == 1
        cleared = client.post("/api/insights/notifications/clear-read")
        assert cleared.status_code == 200 and cleared.json()["deleted"] == 2
        assert client.get("/api/insights/notifications").json()["total"] == 0


def test_notification_rules_filtering_quiet_hours_and_dedup(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path)
    url = "https://example.com/news"
    # Choose a fixed local timestamp at 23:30 so quiet hours 23 -> 7 matches.
    quiet_ts = int(datetime(2026, 12, 18, 23, 30, 0).timestamp())
    active_ts = int(datetime(2026, 12, 18, 10, 0, 0).timestamp())

    task = create_monitor_for_url(
        db,
        url,
        name="News",
        mode="json_api",
        config={"json_path": "msg"},
        authorize_url=True,
        now_fn=lambda: active_ts,
    )
    fetcher = _make_fetcher(
        [
            RawResponse(200, {"Content-Type": "application/json"}, b'{"msg":"init"}'),
            RawResponse(200, {"Content-Type": "application/json"}, b'{"msg":"minor update"}'),
            RawResponse(200, {"Content-Type": "application/json"}, b'{"msg":"urgent security"}'),
            RawResponse(
                200, {"Content-Type": "application/json"}, b'{"msg":"urgent during quiet"}'
            ),
        ],
        db=db,
    )

    # Configure global rule: keyword_filter="urgent", quiet hours 23..7
    upsert_notification_rule(
        db,
        task_id=0,
        enabled=True,
        kinds=["json_changed"],
        keyword_filter="urgent",
        quiet_start_hour=23,
        quiet_end_hour=7,
    )

    # 1. Baseline
    run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: active_ts)
    # 2. Non-matching keyword ("minor update") -> filtered out
    run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: active_ts + 60)
    assert list_notifications(db).total == 0

    # 3. Matching keyword during active hour -> creates notification
    r3 = run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: active_ts + 120)
    assert list_notifications(db).total == 1

    # 4. Re-inserting same event dedup_key produces 0 duplicates
    with db.transaction() as conn:
        dups = create_notifications_in_tx(
            conn,
            task_id=task.id,
            task_name="News",
            events=r3.added_events,
            created_at=active_ts + 125,
        )
    assert dups == []
    assert list_notifications(db).total == 1

    # 5. Matching keyword during quiet hour (23:30) -> suppressed
    run_monitor_task(db, task.id, fetcher, manual=True, now_fn=lambda: quiet_ts)
    assert list_notifications(db).total == 1


def test_notification_channels_masking_validation_dispatch_and_restore(tmp_path: Path) -> None:
    db = _make_v4_db(tmp_path)

    # Create a Feishu channel with secret; verify masking in list output.
    ch = upsert_notification_channel(
        db,
        channel_type="feishu",
        name="飞书告警群",
        enabled=True,
        config={
            "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-token-1234",
            "secret": "my-signing-secret-xyz",
        },
    )
    assert ch.implemented is False
    assert "secret-token-1234" not in str(ch.config_masked)
    assert "my-signing-secret-xyz" not in str(ch.config_masked)

    # Custom registered channel receives dispatched notifications and errors are isolated.
    received: list[str] = []

    class _CustomChannel:
        channel_type = "feishu"
        implemented = True

        def send(
            self, notification: NotificationView, config: Mapping[str, Any]
        ) -> ChannelDeliveryResult:
            received.append(f"{notification.title}|{config.get('webhook_url', '')}")
            return ChannelDeliveryResult("feishu", True, "ok")

    dispatcher = NotificationDispatcher()
    dispatcher.register(_CustomChannel())
    sample = NotificationView(
        id=1,
        task_id=None,
        event_id=None,
        dedup_key="k1",
        kind="json_changed",
        severity="info",
        title="Test Alert",
        body="Changed",
        url="https://example.com/",
        before_text="a",
        after_text="b",
        task_name="Demo",
        is_read=False,
        read_at=None,
        created_at=1_700_000_000,
    )
    results = dispatcher.dispatch_external(db, [sample])
    assert len(results) == 1 and results[0].delivered is True
    assert len(received) == 1 and "Test Alert" in received[0]

    # Restore backup must disable all external notification channels.
    backup = create_backup(db.path, db.backups_dir, "notif-channels")
    restore_backup(db.path, db.backups_dir, backup, expected_version=INSIGHTS_SCHEMA_VERSION)
    restored = list_notification_channels(db)
    assert len(restored) == 1 and restored[0].enabled is False


def test_v3_mode_blocks_notification_endpoints(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "v3", settings=Settings(insights_enabled=False))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        resp = client.get("/api/insights/notifications")
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "insights_disabled"

        bad_feishu = client.post(
            "/api/insights/notifications/channels",
            json={"channel_type": "feishu", "name": "x", "config": {}},
        )
        assert bad_feishu.status_code == 409
