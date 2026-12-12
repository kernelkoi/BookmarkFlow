"""Applications and clients for the tests of the entry layers, each over its own directory.

``tests/conftest.py`` only provides databases and fake browser trees. A test that needs the whole
application builds one with ``build_test_app`` and starts it with ``running_client``, so that the
database, the fake browsers and (unless a test brings its own) the frontend never touch anything
outside ``tmp_path``.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import create_app
from app.settings import Settings

BASE_URL = "http://127.0.0.1:8000"


def isolated_settings(tmp_path: Path, **overrides: Any) -> Settings:
    """Settings whose database and browser directories are under ``tmp_path``."""
    return Settings(data_dir=tmp_path / "data", browser_base_dir=tmp_path / "browsers", **overrides)


def build_test_app(tmp_path: Path, static_dir: Path | None = None, **overrides: Any) -> FastAPI:
    """An application over ``tmp_path``; without a frontend unless ``static_dir`` says otherwise."""
    return create_app(
        settings=isolated_settings(tmp_path, **overrides),
        static_dir=static_dir if static_dir is not None else tmp_path / "no-frontend",
    )


@contextmanager
def running_client(
    tmp_path: Path, static_dir: Path | None = None, **overrides: Any
) -> Iterator[TestClient]:
    """A client of a started application: schema created, MCP session manager running."""
    app = build_test_app(tmp_path, static_dir=static_dir, **overrides)
    with TestClient(app, base_url=BASE_URL) as client:
        yield client
