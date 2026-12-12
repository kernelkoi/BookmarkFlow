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
    )
