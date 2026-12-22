"""Optional, isolated browser rendering for explicitly opted-in monitor tasks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.services.web.fetcher import FetchError, FetchResult, SafeFetcher

MAX_BROWSER_WAIT_MS = 10_000
MAX_BROWSER_BODY_BYTES = 8 * 1024 * 1024
ALLOWED_WAIT_UNTIL = frozenset({"domcontentloaded", "load", "networkidle"})


@dataclass(frozen=True, slots=True)
class BrowserRenderConfig:
    wait_until: str = "domcontentloaded"
    wait_ms: int = 0
    wait_for_selector: str = ""


def browser_config_from_mapping(config: dict[str, Any]) -> BrowserRenderConfig:
    wait_until = str(config.get("wait_until", "domcontentloaded")).strip().lower()
    if wait_until not in ALLOWED_WAIT_UNTIL:
        raise FetchError("invalid_browser_config", "浏览器等待策略不受支持")
    try:
        wait_ms = int(config.get("wait_ms", 0))
    except (TypeError, ValueError):
        raise FetchError("invalid_browser_config", "浏览器等待时间必须是整数") from None
    if wait_ms < 0 or wait_ms > MAX_BROWSER_WAIT_MS:
        raise FetchError(
            "invalid_browser_config",
            f"浏览器等待时间必须在 0 到 {MAX_BROWSER_WAIT_MS} 毫秒之间",
        )
    selector = str(config.get("wait_for_selector", "")).strip()
    if len(selector) > 200:
        raise FetchError("invalid_browser_config", "等待选择器不能超过 200 个字符")
    return BrowserRenderConfig(wait_until=wait_until, wait_ms=wait_ms, wait_for_selector=selector)


class BrowserRenderer:
    """Render one page in a fresh isolated context with request policy checks."""

    def __init__(
        self,
        fetcher: SafeFetcher,
        *,
        channel: str = "msedge",
        timeout_seconds: float | None = None,
        max_body_bytes: int = MAX_BROWSER_BODY_BYTES,
    ) -> None:
        self._fetcher = fetcher
        self._channel = channel.strip() or "msedge"
        self._timeout_ms = int(
            max(1.0, timeout_seconds or 20.0) * 1000
        )
        self._max_body_bytes = max(1, int(max_body_bytes))

    def render(self, url: str, config: dict[str, Any] | None = None) -> FetchResult:
        normalized = self._fetcher.validate_url(url)
        render_config = browser_config_from_mapping(config or {})
        try:
            from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise FetchError(
                "browser_unavailable",
                "浏览器渲染未安装 Playwright，请安装 browser 可选依赖",
            ) from None

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(channel=self._channel, headless=True)
                try:
                    context = browser.new_context()
                    page = context.new_page()
                    root_origin = _origin_of(normalized)

                    def guard_request(route: Any, request: Any) -> None:
                        try:
                            self._fetcher.validate_browser_request(request.url, root_origin)
                        except FetchError:
                            route.abort()
                        else:
                            route.continue_()

                    page.route("**/*", guard_request)
                    response = page.goto(
                        normalized,
                        wait_until=render_config.wait_until,
                        timeout=self._timeout_ms,
                    )
                    if render_config.wait_for_selector:
                        page.wait_for_selector(
                            render_config.wait_for_selector,
                            state="attached",
                            timeout=self._timeout_ms,
                        )
                    if render_config.wait_ms:
                        page.wait_for_timeout(render_config.wait_ms)
                    html = page.locator("html").evaluate("element => element.outerHTML")
                    body = str(html).encode("utf-8")
                    if len(body) > self._max_body_bytes:
                        raise FetchError("content_too_large", "浏览器渲染结果超过大小上限")
                    status = int(response.status) if response is not None else 200
                    content_type = (
                        str(response.headers.get("content-type", "text/html"))
                        if response is not None
                        else "text/html"
                    )
                    return FetchResult(
                        final_url=page.url,
                        status_code=status,
                        not_modified=False,
                        body=body,
                        content_type=content_type,
                        etag=None,
                        last_modified=None,
                    )
                finally:
                    context.close()
                    browser.close()
        except FetchError:
            raise
        except PlaywrightTimeoutError:
            raise FetchError("browser_timeout", "浏览器渲染超时") from None
        except Exception as exc:
            raise FetchError("browser_failed", "浏览器渲染失败") from exc


class BrowserFetcher:
    """Fetch-like adapter so existing page caching can consume rendered HTML."""

    def __init__(
        self, base: SafeFetcher, renderer: BrowserRenderer, config: dict[str, Any]
    ) -> None:
        self._base = base
        self._renderer = renderer
        self._config = dict(config)

    @property
    def allowed_urls(self) -> frozenset[str]:
        return self._base.allowed_urls

    def acquire_slot(self):
        return self._base.acquire_slot()

    def fetch(self, url: str, **_kwargs: Any) -> FetchResult:
        return self._renderer.render(url, self._config)


def _origin_of(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    return (parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port or 443)
