"""Runtime settings, read from ``BOOKMARKFLOW_*`` environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

ENV_PREFIX = "BOOKMARKFLOW_"
REPO_ROOT = Path(__file__).resolve().parents[2]


def default_browser_base_dir() -> Path:
    """Root of the per-user browser directories (``%LOCALAPPDATA%``)."""
    local = os.environ.get("LOCALAPPDATA", "").strip()
    return Path(local) if local else Path.home() / "AppData" / "Local"


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: REPO_ROOT / "data")
    host: str = "127.0.0.1"
    port: int = 8000
    browser_base_dir: Path = field(default_factory=default_browser_base_dir)
    max_upload_mb: int = 50
    backup_keep: int = 20
    insights_enabled: bool = False
    mcp_write_enabled: bool = False
    allowed_fetch_urls: tuple[str, ...] = ()
    fetch_proxy_url: str | None = None
    fetch_timeout_seconds: float = 10.0
    fetch_max_concurrency: int = 2
    fetch_cache_ttl_seconds: int = 3600
    monitor_scheduler_enabled: bool = True
    monitor_poll_interval_seconds: float = 5.0


def _load_path(env: Mapping[str, str], name: str, default: Path) -> Path:
    raw = env.get(ENV_PREFIX + name, "").strip()
    return Path(raw) if raw else default


def _load_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(ENV_PREFIX + name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"环境变量 {ENV_PREFIX}{name} 必须是整数，当前值：{raw}") from None


def _load_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    raw = env.get(ENV_PREFIX + name, "").strip().lower()
    if not raw:
        return default
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"环境变量 {ENV_PREFIX}{name} 必须是布尔值，当前值：{raw}")


def _load_url_list(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    raw = env.get(ENV_PREFIX + name, "").strip()
    if not raw:
        return ()
    items = [part.strip() for chunk in raw.splitlines() for part in chunk.split(",")]
    return tuple(item for item in items if item)


def _load_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(ENV_PREFIX + name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f"环境变量 {ENV_PREFIX}{name} 必须是数字，当前值：{raw}") from None


def _load_local_proxy(env: Mapping[str, str], name: str) -> str | None:
    raw = env.get(ENV_PREFIX + name, "").strip()
    if not raw:
        return None
    from app.services.web.fetcher import validate_local_proxy_url

    return validate_local_proxy_url(raw)


def load_settings() -> Settings:
    """Build settings from the process environment; unset variables take defaults."""
    env = os.environ
    return Settings(
        data_dir=_load_path(env, "DATA_DIR", REPO_ROOT / "data"),
        host=env.get(ENV_PREFIX + "HOST", "").strip() or "127.0.0.1",
        port=_load_int(env, "PORT", 8000),
        browser_base_dir=_load_path(env, "BROWSER_BASE_DIR", default_browser_base_dir()),
        max_upload_mb=_load_int(env, "MAX_UPLOAD_MB", 50),
        backup_keep=_load_int(env, "BACKUP_KEEP", 20),
        insights_enabled=_load_bool(env, "INSIGHTS_ENABLED", False),
        mcp_write_enabled=_load_bool(env, "MCP_WRITE_ENABLED", False),
        allowed_fetch_urls=_load_url_list(env, "ALLOWED_FETCH_URLS"),
        fetch_proxy_url=_load_local_proxy(env, "FETCH_PROXY"),
        monitor_scheduler_enabled=_load_bool(env, "MONITOR_SCHEDULER_ENABLED", True),
        monitor_poll_interval_seconds=max(
            0.5, _load_float(env, "MONITOR_POLL_INTERVAL_SECONDS", 5.0)
        ),
    )
