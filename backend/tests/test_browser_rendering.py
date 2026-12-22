"""Browser-rendering seams using a controlled renderer stub and fetch policy checks."""

from pathlib import Path

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.web.browser import BrowserFetcher
from app.services.web.fetcher import FetchError, FetchResult, RawResponse, SafeFetcher
from app.services.web.monitors import create_monitor_for_url, run_monitor_task
from app.settings import Settings

PUBLIC_IP = "93.184.216.34"
URL = "https://example.com/dynamic"


class DynamicRenderer:
    def __init__(self, bodies: list[bytes]) -> None:
        self._bodies = iter(bodies)

    def render(self, url: str, config: dict[str, object]) -> FetchResult:
        return FetchResult(
            final_url=url,
            status_code=200,
            not_modified=False,
            body=next(self._bodies),
            content_type="text/html",
            etag=None,
            last_modified=None,
        )


def make_db(tmp_path: Path) -> Database:
    settings = Settings(data_dir=tmp_path / "v4", insights_enabled=True)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    return db


def make_fetcher() -> SafeFetcher:
    return SafeFetcher(
        allowed_urls=(URL,),
        resolver=lambda _host, _port: [PUBLIC_IP],
        transport=lambda _request: RawResponse(200, {"Content-Type": "text/html"}, b""),
    )


def test_browser_render_mode_detects_dynamic_page_text(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    task = create_monitor_for_url(
        db,
        URL,
        mode="page_text",
        config={"render_mode": "browser", "wait_ms": 100},
        authorize_url=True,
        now_fn=lambda: 1_700_000_000,
    )
    renderer = DynamicRenderer(
        [
            b"<main><p>Initial</p></main>",
            b"<main><p>Initial</p><p>Loaded after JavaScript</p></main>",
        ]
    )
    fetcher = make_fetcher()
    first = run_monitor_task(
        db, task.id, fetcher, renderer=renderer, manual=True, now_fn=lambda: 1_700_000_000
    )
    assert first.baseline_initialized
    second = run_monitor_task(
        db, task.id, fetcher, renderer=renderer, manual=True, now_fn=lambda: 1_700_000_060
    )
    assert len(second.added_events) == 1
    assert "Loaded after JavaScript" in second.added_events[0].after_text


def test_browser_render_mode_uses_selector_after_dynamic_render(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    task = create_monitor_for_url(
        db,
        URL,
        mode="selector",
        config={
            "render_mode": "browser",
            "wait_for_selector": "main .price",
            "selector": "main .price",
        },
        authorize_url=True,
        now_fn=lambda: 1_700_000_000,
    )
    renderer = DynamicRenderer(
        [
            b"<main><span class='price'>$10</span></main>",
            b"<main><span class='price'>$12</span></main>",
        ]
    )
    fetcher = make_fetcher()
    run_monitor_task(
        db, task.id, fetcher, renderer=renderer, manual=True, now_fn=lambda: 1_700_000_000
    )
    result = run_monitor_task(
        db, task.id, fetcher, renderer=renderer, manual=True, now_fn=lambda: 1_700_000_060
    )
    assert len(result.added_events) == 1
    assert result.added_events[0].before_text == "$10"
    assert result.added_events[0].after_text == "$12"


def test_browser_fetcher_preserves_base_allowlist_and_slot() -> None:
    base = make_fetcher()
    renderer = DynamicRenderer([b"<main>ok</main>"])
    browser = BrowserFetcher(base, renderer, {"render_mode": "browser"})
    assert browser.allowed_urls == frozenset({URL})
    with browser.acquire_slot():
        result = browser.fetch(URL)
    assert result.body == b"<main>ok</main>"


def test_browser_request_policy_allows_same_origin_and_blocks_cross_origin() -> None:
    fetcher = make_fetcher()
    fetcher.validate_browser_request(
        "https://example.com/assets/app.js?v=1", ("https", "example.com", 443)
    )
    with pytest.raises(FetchError, match="目标地址不在允许访问清单中"):
        fetcher.validate_browser_request(
            "https://cdn.example.net/app.js", ("https", "example.com", 443)
        )
    with pytest.raises(FetchError, match="公开 HTTPS"):
        fetcher.validate_browser_request("http://example.com/app.js", ("https", "example.com", 443))


def test_browser_mode_rejects_unsupported_monitor_modes(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    with pytest.raises(ApiError, match="浏览器渲染模式只支持网页内容监控"):
        create_monitor_for_url(
            db,
            URL,
            mode="json_api",
            config={"render_mode": "browser"},
            authorize_url=True,
        )

