"""Shared test fixtures.

Every database lives in its own directory under ``tmp_path``; the fake browser
tree sits next to it, so no test ever reads the real ``%LOCALAPPDATA%``.
"""

import json
from collections.abc import Callable, Mapping
from itertools import count
from pathlib import Path

import pytest

from app.db import Database
from app.services.library.chrome_reader import BROWSERS
from app.settings import Settings

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def make_db(tmp_path: Path) -> Callable[[], Database]:
    """Factory: each call creates a fresh, initialized database in its own directory."""
    counter = count()

    def _make() -> Database:
        data_dir = tmp_path / f"data-{next(counter)}"
        settings = Settings(data_dir=data_dir, browser_base_dir=data_dir / "browsers")
        db = Database(data_dir / "bookmarkflow.db", settings)
        db.init_schema()
        return db

    return _make


@pytest.fixture
def fixture_bytes() -> Callable[[str], bytes]:
    """Read a synthetic fixture file as bytes."""
    return lambda name: (FIXTURES_DIR / name).read_bytes()


@pytest.fixture
def make_browser() -> Callable[..., Path]:
    """Factory for a fake browser tree: ``<base>/<User Data>/<profile>/Bookmarks``.

    ``profiles`` maps a profile directory to its ``Bookmarks`` content (bytes or
    something JSON-serializable); ``local_state`` is written next to the profiles.
    Returns the ``User Data`` directory.
    """

    def _make(
        base_dir: Path,
        kind: str,
        profiles: Mapping[str, bytes | Mapping[str, object]],
        local_state: bytes | Mapping[str, object] | None = None,
    ) -> Path:
        user_data_dir = base_dir / BROWSERS[kind][1]
        for profile, bookmarks in profiles.items():
            profile_dir = user_data_dir / profile
            profile_dir.mkdir(parents=True)
            (profile_dir / "Bookmarks").write_bytes(_as_bytes(bookmarks))
        if local_state is not None:
            (user_data_dir / "Local State").write_bytes(_as_bytes(local_state))
        return user_data_dir

    return _make


def _as_bytes(content: bytes | Mapping[str, object]) -> bytes:
    if isinstance(content, bytes):
        return content
    return json.dumps(content, ensure_ascii=False, indent=2).encode("utf-8")
