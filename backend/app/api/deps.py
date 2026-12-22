"""Request dependencies: the objects a route takes from the application that serves the request."""

from fastapi import Request

from app.db import Database
from app.errors import ApiError
from app.services.web.browser import BrowserRenderer
from app.services.web.fetcher import SafeFetcher
from app.settings import Settings

MB = 1024 * 1024


def get_db(request: Request) -> Database:
    """The database the application was created with (``app.state.db``)."""
    db: Database = request.app.state.db
    return db


def get_settings(request: Request) -> Settings:
    """The settings the application was created with (``app.state.settings``)."""
    settings: Settings = request.app.state.settings
    return settings


def get_fetcher(request: Request) -> SafeFetcher:
    """The controlled outbound HTTPS fetcher bound to ``app.state.fetcher``."""
    fetcher: SafeFetcher = request.app.state.fetcher
    return fetcher


def get_browser_renderer(request: Request) -> BrowserRenderer:
    """The optional Playwright renderer bound to the application lifecycle."""
    return request.app.state.browser_renderer


def get_scheduler(request: Request) -> object | None:
    """The lifecycle-managed ``MonitorScheduler`` bound to ``app.state.monitor_scheduler``."""
    return getattr(request.app.state, "monitor_scheduler", None)


def max_upload_bytes(settings: Settings) -> int:
    """``max_upload_mb`` in bytes; a negative setting allows nothing, the same as 0."""
    return max(0, settings.max_upload_mb) * MB


def payload_too_large(settings: Settings, actual_bytes: int) -> ApiError:
    """The 413 error for a request body of ``actual_bytes`` bytes, with both sizes in MB."""
    return ApiError(
        413,
        "payload_too_large",
        f"内容共 {actual_bytes / MB:.1f} MB，超过单次上传上限 {settings.max_upload_mb} MB",
    )
