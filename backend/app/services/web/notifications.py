"""Unified in-app notification center, custom rules, deduplication, and channel extension hooks."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import urlsplit

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError

logger = logging.getLogger(__name__)

VALID_CHANNEL_TYPES = frozenset({"in_app", "windows_toast", "webhook", "feishu"})
VALID_EVENT_KINDS = frozenset(
    {
        "new_link",
        "keyword_match",
        "text_changed",
        "selector_changed",
        "json_changed",
        "rss_item",
        "status_changed",
    }
)
_SENSITIVE_CONFIG_KEYS = frozenset({"secret", "token", "signing_secret", "webhook_url", "url"})


@dataclass(frozen=True, slots=True)
class NotificationView:
    id: int
    task_id: int | None
    event_id: int | None
    dedup_key: str
    kind: str
    severity: str
    title: str
    body: str
    url: str
    before_text: str
    after_text: str
    task_name: str
    is_read: bool
    read_at: int | None
    created_at: int


@dataclass(frozen=True, slots=True)
class NotificationPage:
    items: tuple[NotificationView, ...]
    total: int
    unread_count: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class NotificationRuleView:
    task_id: int
    enabled: bool
    kinds: tuple[str, ...]
    keyword_filter: str
    quiet_start_hour: int | None
    quiet_end_hour: int | None
    updated_at: int


@dataclass(frozen=True, slots=True)
class NotificationChannelView:
    id: int
    channel_type: str
    name: str
    enabled: bool
    config_masked: dict[str, Any]
    implemented: bool
    created_at: int
    updated_at: int


@dataclass(frozen=True, slots=True)
class ChannelDeliveryResult:
    channel_type: str
    delivered: bool
    detail: str


class NotificationChannel(Protocol):
    """Extension interface for external notification channels (Windows Toast, Webhook, Feishu)."""

    channel_type: str
    implemented: bool

    def send(
        self, notification: NotificationView, config: Mapping[str, Any]
    ) -> ChannelDeliveryResult: ...


class _StubExternalChannel:
    """Safe placeholder adapter reserving the extension contract without unapproved outbound IO."""

    implemented = False

    def __init__(self, channel_type: str, note: str) -> None:
        self.channel_type = channel_type
        self._note = note

    def send(
        self, notification: NotificationView, config: Mapping[str, Any]
    ) -> ChannelDeliveryResult:
        _ = (notification, config)
        return ChannelDeliveryResult(
            channel_type=self.channel_type,
            delivered=False,
            detail=self._note,
        )


class NotificationDispatcher:
    """Registry that dispatches committed notifications to registered channel adapters."""

    def __init__(self) -> None:
        self._channels: dict[str, NotificationChannel] = {}
        self.register(
            _StubExternalChannel(
                "windows_toast",
                "已预留 Windows 原生通知接口，将在第四阶段桌面端（Tauri 2）接入",
            )
        )
        self.register(
            _StubExternalChannel(
                "webhook",
                "已预留 Webhook 通知接口，待显式开启外部投递策略后启用",
            )
        )
        self.register(
            _StubExternalChannel(
                "feishu",
                "已预留飞书机器人通知接口，待显式开启外部投递策略后启用",
            )
        )

    def register(self, channel: NotificationChannel) -> None:
        self._channels[channel.channel_type] = channel

    def is_implemented(self, channel_type: str) -> bool:
        if channel_type == "in_app":
            return True
        ch = self._channels.get(channel_type)
        return bool(ch and ch.implemented)

    def dispatch_external(
        self, db: Database, notifications: Sequence[NotificationView]
    ) -> list[ChannelDeliveryResult]:
        """Dispatch committed notifications to enabled external channels strictly outside DB tx."""
        if not notifications or db.schema_version != INSIGHTS_SCHEMA_VERSION:
            return []
        with db.read_snapshot() as conn:
            rows = conn.execute(
                """
                SELECT channel_type, config_json
                FROM notification_channels
                WHERE enabled = 1 AND channel_type <> 'in_app'
                ORDER BY id ASC
                """
            ).fetchall()
        results: list[ChannelDeliveryResult] = []
        for row in rows:
            ch_type = str(row["channel_type"])
            adapter = self._channels.get(ch_type)
            if adapter is None:
                continue
            cfg = _parse_json_dict(row["config_json"])
            for item in notifications:
                try:
                    results.append(adapter.send(item, cfg))
                except Exception as exc:
                    logger.exception("Notification channel %s failed", ch_type)
                    results.append(
                        ChannelDeliveryResult(
                            channel_type=ch_type,
                            delivered=False,
                            detail=f"{type(exc).__name__}: {exc}",
                        )
                    )
        return results


DEFAULT_DISPATCHER = NotificationDispatcher()


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _parse_json_str_list(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return tuple(str(x) for x in parsed if isinstance(x, str))
    except ValueError:
        pass
    return ()


def _mask_secret(value: str) -> str:
    if len(value) <= 8:
        return "***" if value else ""
    return f"{value[:4]}***{value[-4:]}"


def _mask_config(config: Mapping[str, Any]) -> dict[str, Any]:
    masked: dict[str, Any] = {}
    for k, v in config.items():
        if k.lower() in _SENSITIVE_CONFIG_KEYS and isinstance(v, str):
            masked[k] = _mask_secret(v)
        else:
            masked[k] = v
    return masked


def _row_to_notification(row: sqlite3.Row) -> NotificationView:
    return NotificationView(
        id=int(row["id"]),
        task_id=int(row["task_id"]) if row["task_id"] is not None else None,
        event_id=int(row["event_id"]) if row["event_id"] is not None else None,
        dedup_key=str(row["dedup_key"]),
        kind=str(row["kind"]),
        severity=str(row["severity"]),
        title=str(row["title"]),
        body=str(row["body"]),
        url=str(row["url"]),
        before_text=str(row["before_text"]),
        after_text=str(row["after_text"]),
        task_name=str(row["task_name"]),
        is_read=bool(row["is_read"]),
        read_at=int(row["read_at"]) if row["read_at"] is not None else None,
        created_at=int(row["created_at"]),
    )


def _row_to_rule(row: sqlite3.Row) -> NotificationRuleView:
    return NotificationRuleView(
        task_id=int(row["task_id"]),
        enabled=bool(row["enabled"]),
        kinds=_parse_json_str_list(row["kinds_json"]),
        keyword_filter=str(row["keyword_filter"] or ""),
        quiet_start_hour=(
            int(row["quiet_start_hour"]) if row["quiet_start_hour"] is not None else None
        ),
        quiet_end_hour=(
            int(row["quiet_end_hour"]) if row["quiet_end_hour"] is not None else None
        ),
        updated_at=int(row["updated_at"] or 0),
    )


def _in_quiet_hours(start: int | None, end: int | None, now_ts: int) -> bool:
    if start is None or end is None or start == end:
        return False
    hour = datetime.fromtimestamp(now_ts).hour
    if start < end:
        return start <= hour < end
    # Wrap-around across midnight (e.g. 23 -> 7)
    return hour >= start or hour < end


def _load_effective_rule(conn: sqlite3.Connection, task_id: int) -> NotificationRuleView:
    row = conn.execute(
        "SELECT * FROM notification_rules WHERE task_id = ?", (task_id,)
    ).fetchone()
    if row is None and task_id != 0:
        row = conn.execute("SELECT * FROM notification_rules WHERE task_id = 0").fetchone()
    if row is None:
        return NotificationRuleView(
            task_id=task_id,
            enabled=True,
            kinds=(),
            keyword_filter="",
            quiet_start_hour=None,
            quiet_end_hour=None,
            updated_at=0,
        )
    return _row_to_rule(row)


def _matches_rule(
    rule: NotificationRuleView,
    *,
    kind: str,
    title: str,
    summary: str,
    after_text: str,
    now_ts: int,
) -> bool:
    if not rule.enabled:
        return False
    if _in_quiet_hours(rule.quiet_start_hour, rule.quiet_end_hour, now_ts):
        return False
    if rule.kinds and kind not in rule.kinds:
        return False
    needle = rule.keyword_filter.strip().lower()
    if needle:
        haystack = f"{title}\n{summary}\n{after_text}".lower()
        if needle not in haystack:
            return False
    return True


def _severity_for_kind(kind: str, title: str) -> str:
    if kind == "status_changed" and ("不可用" in title or "异常" in title):
        return "critical"
    if kind == "keyword_match":
        return "warning"
    return "info"


def create_notifications_in_tx(
    conn: sqlite3.Connection,
    *,
    task_id: int,
    task_name: str,
    events: Sequence[Any],
    created_at: int,
) -> list[NotificationView]:
    """Create deduplicated in-app notifications for monitor events inside an active transaction."""
    if not events:
        return []
    rule = _load_effective_rule(conn, task_id)
    created: list[NotificationView] = []
    for ev in events:
        if not _matches_rule(
            rule,
            kind=ev.kind,
            title=ev.title,
            summary=ev.summary,
            after_text=ev.after_text,
            now_ts=created_at,
        ):
            continue
        dedup_key = f"task:{task_id}:event:{ev.event_key or ev.id}"
        severity = _severity_for_kind(ev.kind, ev.title)
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO notifications
                (task_id, event_id, dedup_key, kind, severity, title, body, url,
                 before_text, after_text, task_name, is_read, read_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)
            """,
            (
                task_id,
                ev.id,
                dedup_key,
                ev.kind,
                severity,
                ev.title,
                ev.summary,
                ev.url,
                ev.before_text,
                ev.after_text,
                task_name,
                created_at,
            ),
        )
        if cur.rowcount == 1:
            row = conn.execute(
                "SELECT * FROM notifications WHERE id = ?", (int(cur.lastrowid),)
            ).fetchone()
            if row is not None:
                created.append(_row_to_notification(row))
    return created


def list_notifications(
    db: Database,
    *,
    unread_only: bool = False,
    task_id: int | None = None,
    kind: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> NotificationPage:
    _require_v4(db)
    clauses: list[str] = []
    params: list[Any] = []
    if unread_only:
        clauses.append("is_read = 0")
    if task_id is not None:
        clauses.append("task_id = ?")
        params.append(task_id)
    if kind:
        clauses.append("kind = ?")
        params.append(kind)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with db.read_snapshot() as conn:
        total = int(
            conn.execute(f"SELECT COUNT(*) FROM notifications {where}", params).fetchone()[0]
        )
        unread_count = int(
            conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read = 0").fetchone()[0]
        )
        rows = conn.execute(
            f"SELECT * FROM notifications {where} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    return NotificationPage(
        items=tuple(_row_to_notification(r) for r in rows),
        total=total,
        unread_count=unread_count,
        limit=limit,
        offset=offset,
    )


def unread_notification_count(db: Database) -> int:
    _require_v4(db)
    with db.read_snapshot() as conn:
        return int(
            conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read = 0").fetchone()[0]
        )


def mark_notification_read(
    db: Database,
    notification_id: int,
    *,
    is_read: bool = True,
    now_fn: Callable[[], int] | None = None,
) -> NotificationView:
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))
    read_at = int(clock()) if is_read else None
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE notifications SET is_read = ?, read_at = ? WHERE id = ?",
            (1 if is_read else 0, read_at, notification_id),
        )
        if cur.rowcount == 0:
            raise ApiError(404, "notification_not_found", f"通知 {notification_id} 不存在")
        row = conn.execute(
            "SELECT * FROM notifications WHERE id = ?", (notification_id,)
        ).fetchone()
        assert row is not None
        return _row_to_notification(row)


def mark_all_notifications_read(
    db: Database,
    *,
    task_id: int | None = None,
    now_fn: Callable[[], int] | None = None,
) -> int:
    _require_v4(db)
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())
    with db.transaction() as conn:
        if task_id is not None:
            cur = conn.execute(
                "UPDATE notifications SET is_read = 1, read_at = ? "
                "WHERE is_read = 0 AND task_id = ?",
                (now, task_id),
            )
        else:
            cur = conn.execute(
                "UPDATE notifications SET is_read = 1, read_at = ? WHERE is_read = 0",
                (now,),
            )
        return int(cur.rowcount)


def delete_notification(db: Database, notification_id: int) -> None:
    _require_v4(db)
    with db.transaction() as conn:
        cur = conn.execute("DELETE FROM notifications WHERE id = ?", (notification_id,))
        if cur.rowcount == 0:
            raise ApiError(404, "notification_not_found", f"通知 {notification_id} 不存在")


def clear_read_notifications(db: Database) -> int:
    _require_v4(db)
    with db.transaction() as conn:
        cur = conn.execute("DELETE FROM notifications WHERE is_read = 1")
        return int(cur.rowcount)


def get_notification_rule(db: Database, task_id: int = 0) -> NotificationRuleView:
    _require_v4(db)
    with db.read_snapshot() as conn:
        row = conn.execute(
            "SELECT * FROM notification_rules WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return NotificationRuleView(
                task_id=task_id,
                enabled=True,
                kinds=(),
                keyword_filter="",
                quiet_start_hour=None,
                quiet_end_hour=None,
                updated_at=0,
            )
        return _row_to_rule(row)


def upsert_notification_rule(
    db: Database,
    *,
    task_id: int = 0,
    enabled: bool = True,
    kinds: Sequence[str] = (),
    keyword_filter: str = "",
    quiet_start_hour: int | None = None,
    quiet_end_hour: int | None = None,
    now_fn: Callable[[], int] | None = None,
) -> NotificationRuleView:
    _require_v4(db)
    if task_id < 0:
        raise ApiError(400, "invalid_task_id", "规则归属任务 ID 不能为负数")
    clean_kinds = sorted({k.strip() for k in kinds if k.strip()})
    for k in clean_kinds:
        if k not in VALID_EVENT_KINDS:
            raise ApiError(400, "invalid_event_kind", f"不支持的事件类型：{k}")
    if (quiet_start_hour is None) != (quiet_end_hour is None):
        raise ApiError(400, "invalid_quiet_hours", "免打扰开始与结束小时必须同时设置或同时留空")
    for h in (quiet_start_hour, quiet_end_hour):
        if h is not None and (h < 0 or h > 23):
            raise ApiError(400, "invalid_quiet_hours", "免打扰小时必须在 0 到 23 之间")

    clean_kw = keyword_filter.strip()[:200]
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())
    kinds_json = json.dumps(clean_kinds, ensure_ascii=False)

    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO notification_rules
                (task_id, enabled, kinds_json, keyword_filter,
                 quiet_start_hour, quiet_end_hour, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                enabled = excluded.enabled,
                kinds_json = excluded.kinds_json,
                keyword_filter = excluded.keyword_filter,
                quiet_start_hour = excluded.quiet_start_hour,
                quiet_end_hour = excluded.quiet_end_hour,
                updated_at = excluded.updated_at
            """,
            (
                task_id,
                1 if enabled else 0,
                kinds_json,
                clean_kw,
                quiet_start_hour,
                quiet_end_hour,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM notification_rules WHERE task_id = ?", (task_id,)
        ).fetchone()
        assert row is not None
        return _row_to_rule(row)


def _validate_channel_config(channel_type: str, config: Mapping[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    if channel_type in ("webhook", "feishu"):
        raw_url = str(config.get("webhook_url", "")).strip()
        if raw_url:
            parsed = urlsplit(raw_url)
            if parsed.scheme.lower() != "https" or not parsed.netloc:
                raise ApiError(400, "invalid_webhook_url", "Webhook 地址必须是合法的 HTTPS URL")
            if channel_type == "feishu" and parsed.hostname not in (
                "open.feishu.cn",
                "open.larksuite.com",
            ):
                raise ApiError(
                    400,
                    "invalid_feishu_url",
                    "飞书机器人地址必须为 open.feishu.cn 或 open.larksuite.com 域名",
                )
            clean["webhook_url"] = raw_url
        secret = str(config.get("secret", "")).strip()[:200]
        if secret:
            clean["secret"] = secret
    return clean


def list_notification_channels(
    db: Database, *, dispatcher: NotificationDispatcher = DEFAULT_DISPATCHER
) -> list[NotificationChannelView]:
    _require_v4(db)
    with db.read_snapshot() as conn:
        rows = conn.execute("SELECT * FROM notification_channels ORDER BY id ASC").fetchall()
    return [
        NotificationChannelView(
            id=int(row["id"]),
            channel_type=str(row["channel_type"]),
            name=str(row["name"]),
            enabled=bool(row["enabled"]),
            config_masked=_mask_config(_parse_json_dict(row["config_json"])),
            implemented=dispatcher.is_implemented(str(row["channel_type"])),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )
        for row in rows
    ]


def upsert_notification_channel(
    db: Database,
    *,
    channel_type: str,
    name: str,
    enabled: bool = False,
    config: Mapping[str, Any] | None = None,
    channel_id: int | None = None,
    dispatcher: NotificationDispatcher = DEFAULT_DISPATCHER,
    now_fn: Callable[[], int] | None = None,
) -> NotificationChannelView:
    _require_v4(db)
    clean_type = channel_type.strip().lower()
    if clean_type not in VALID_CHANNEL_TYPES:
        raise ApiError(400, "invalid_channel_type", f"不支持的通知渠道类型：{channel_type}")
    clean_name = name.strip()[:80]
    if not clean_name:
        raise ApiError(400, "invalid_channel_name", "渠道名称不能为空")
    clean_cfg = _validate_channel_config(clean_type, config or {})
    cfg_json = json.dumps(clean_cfg, ensure_ascii=False, sort_keys=True)
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())

    with db.transaction() as conn:
        if channel_id is not None:
            cur = conn.execute(
                """
                UPDATE notification_channels
                SET channel_type = ?, name = ?, enabled = ?, config_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (clean_type, clean_name, 1 if enabled else 0, cfg_json, now, channel_id),
            )
            if cur.rowcount == 0:
                raise ApiError(404, "channel_not_found", f"通知渠道 {channel_id} 不存在")
            cid = channel_id
        else:
            cur = conn.execute(
                """
                INSERT INTO notification_channels
                    (channel_type, name, enabled, config_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_type, clean_name, 1 if enabled else 0, cfg_json, now, now),
            )
            cid = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM notification_channels WHERE id = ?", (cid,)).fetchone()
        assert row is not None
        return NotificationChannelView(
            id=int(row["id"]),
            channel_type=str(row["channel_type"]),
            name=str(row["name"]),
            enabled=bool(row["enabled"]),
            config_masked=_mask_config(_parse_json_dict(row["config_json"])),
            implemented=dispatcher.is_implemented(str(row["channel_type"])),
            created_at=int(row["created_at"]),
            updated_at=int(row["updated_at"]),
        )


def delete_notification_channel(db: Database, channel_id: int) -> None:
    _require_v4(db)
    with db.transaction() as conn:
        cur = conn.execute("DELETE FROM notification_channels WHERE id = ?", (channel_id,))
        if cur.rowcount == 0:
            raise ApiError(404, "channel_not_found", f"通知渠道 {channel_id} 不存在")
