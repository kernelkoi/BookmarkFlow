"""``create_app`` and ``python -m app``: what an application is made of and how it starts."""

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import __main__ as app_main
from app import __version__
from app.db import Database
from app.errors import ApiError
from app.main import app as running_app
from app.main import create_app
from app.services.library.sources import import_html_files
from app.settings import load_settings
from tests.app_helpers import BASE_URL, build_test_app, isolated_settings, running_client

type FixtureBytes = Callable[[str], bytes]

INDEX = "<!doctype html><title>BookmarkFlow</title>"
SCRIPT = "console.log('app')"


def built_frontend(tmp_path: Path) -> Path:
    """A directory laid out like ``frontend/dist`` after a build."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(INDEX, encoding="utf-8")
    (dist / "assets" / "app.js").write_text(SCRIPT, encoding="utf-8")
    return dist


def upload(fixture_bytes: FixtureBytes) -> list[tuple[str, tuple[str, bytes, str]]]:
    """One ``files`` field carrying the Chrome export fixture."""
    return [("files", ("chrome_export.html", fixture_bytes("chrome_export.html"), "text/html"))]


# -------------------------------------------------------------------- the factory


def test_an_application_carries_its_database_settings_and_mcp_server(tmp_path: Path) -> None:
    app = build_test_app(tmp_path)
    assert app.title == "BookmarkFlow API"
    assert app.version == __version__
    assert app.state.settings == isolated_settings(tmp_path)
    assert app.state.db.path == tmp_path / "data" / "bookmarkflow.db"
    assert app.state.db.settings is app.state.settings
    assert app.state.mcp.name == "BookmarkFlow"


def test_building_an_application_touches_no_disk(tmp_path: Path) -> None:
    build_test_app(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_data_dir_overrides_the_settings(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "elsewhere", settings=isolated_settings(tmp_path))
    assert app.state.settings.data_dir == tmp_path / "elsewhere"
    assert app.state.db.path == tmp_path / "elsewhere" / "bookmarkflow.db"
    assert app.state.db.settings is app.state.settings


def test_the_module_level_application_follows_the_environment() -> None:
    settings = load_settings()
    assert running_app.state.settings == settings
    assert running_app.state.db.path == settings.data_dir / "bookmarkflow.db"


def test_applications_do_not_share_a_database(tmp_path: Path, fixture_bytes: FixtureBytes) -> None:
    with running_client(tmp_path) as first, running_client(tmp_path / "other") as second:
        response = first.post("/api/sources/import-html", files=upload(fixture_bytes))
        assert response.status_code == 200
        assert [source["name"] for source in first.get("/api/sources").json()] == [
            "chrome_export.html"
        ]
        assert second.get("/api/sources").json() == []
        assert first.app.state.db.path != second.app.state.db.path


def test_api_documentation_is_not_served(tmp_path: Path) -> None:
    with running_client(tmp_path) as client:
        for address in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(address).status_code == 404


# -------------------------------------------------------------------- the frontend


def test_a_built_frontend_is_served_at_every_address(tmp_path: Path) -> None:
    with running_client(tmp_path, static_dir=built_frontend(tmp_path)) as client:
        for address in ("/", "/index.html", "/resources"):
            response = client.get(address)
            assert response.status_code == 200
            assert response.text == INDEX
            assert response.headers["content-type"].startswith("text/html")
            assert response.headers["cache-control"] == "no-cache"
        script = client.get("/assets/app.js")
        assert script.status_code == 200
        assert script.text == SCRIPT


def test_an_unknown_api_address_is_404_json_even_with_a_frontend(tmp_path: Path) -> None:
    with running_client(tmp_path, static_dir=built_frontend(tmp_path)) as client:
        for address in ("/api", "/api/", "/api/xyz", "/api/sources/1/nope"):
            response = client.get(address)
            assert response.status_code == 404
            assert response.json()["detail"]["code"] == "not_found"


def test_without_a_built_frontend_the_root_says_how_to_get_one(tmp_path: Path) -> None:
    with running_client(tmp_path) as client:  # no static directory given: nothing is built
        response = client.get("/")
        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "BookmarkFlow"
        assert body["frontend"] == "not_built"
        assert "npm run build" in body["hint"]
        assert client.get("/resources").status_code == 404


# ------------------------------------------------------------------- python -m app


def old_demo_database(tmp_path: Path, fixture_bytes: FixtureBytes) -> None:
    """A database as the old demo left it: a ``bookmarks`` table and no ``sources`` table."""
    settings = isolated_settings(tmp_path)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    import_html_files(db, [("chrome_export.html", fixture_bytes("chrome_export.html"))])
    conn = db.connect()
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("ALTER TABLE items RENAME TO bookmarks")
        conn.execute("DROP TABLE sources")
    finally:
        conn.close()


def test_an_old_database_fails_on_startup_not_on_creation(
    tmp_path: Path, fixture_bytes: FixtureBytes
) -> None:
    old_demo_database(tmp_path, fixture_bytes)
    app = build_test_app(tmp_path)  # building it is fine
    with pytest.raises(ApiError) as failure, TestClient(app, base_url=BASE_URL):
        pytest.fail("the application started over an old database")
    assert failure.value.code == "legacy_database"


def test_the_command_line_defaults_to_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOOKMARKFLOW_HOST", raising=False)
    monkeypatch.delenv("BOOKMARKFLOW_PORT", raising=False)
    args = app_main.parse_args([])
    assert (args.host, args.port, args.reload) == ("127.0.0.1", 8000, False)
    assert args.migrate_v2 is False


def test_host_and_port_override_the_environment() -> None:
    args = app_main.parse_args(["--host", "0.0.0.0", "--port", "9001", "--reload"])
    assert (args.host, args.port, args.reload) == ("0.0.0.0", 9001, True)
    assert app_main.parse_args(["--migrate-v2"]).migrate_v2 is True


def test_main_prepares_the_database_and_hands_over_to_uvicorn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_main, "app", build_test_app(tmp_path))
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def fake_run(*args: object, **kwargs: object) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(app_main.uvicorn, "run", fake_run)
    assert app_main.main(["--port", "9001", "--reload"]) == 0
    assert (tmp_path / "data" / "bookmarkflow.db").is_file()
    assert calls == [
        (
            ("app.main:app",),
            {
                "host": "127.0.0.1",
                "port": 9001,
                "reload": True,
                "reload_dirs": [str(app_main.APP_DIR)],
            },
        )
    ]


def test_an_old_database_stops_the_start_with_a_way_out(
    tmp_path: Path,
    fixture_bytes: FixtureBytes,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_demo_database(tmp_path, fixture_bytes)
    monkeypatch.setattr(app_main, "app", build_test_app(tmp_path))
    monkeypatch.setattr(app_main.uvicorn, "run", dont_serve)
    assert app_main.main([]) == 1
    err = capsys.readouterr().err
    assert "启动失败" in err
    assert "旧 demo" in err  # the reason, as the database check words it
    assert str(tmp_path / "data" / "bookmarkflow.db") in err
    assert str(tmp_path / "data" / "backups") in err


def test_an_unreadable_database_file_stops_the_start_with_a_way_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "data" / "bookmarkflow.db"
    path.parent.mkdir()
    path.write_bytes(b"this is not a database file, not at all" * 64)
    monkeypatch.setattr(app_main, "app", build_test_app(tmp_path))
    monkeypatch.setattr(app_main.uvicorn, "run", dont_serve)
    assert app_main.main([]) == 1
    err = capsys.readouterr().err
    assert "启动失败" in err
    assert str(path) in err


@pytest.mark.parametrize("args", [[], ["--migrate-v2"]])
def test_cli_refuses_to_start_or_migrate_a_library_in_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
) -> None:
    monkeypatch.setattr(app_main, "app", build_test_app(tmp_path))
    monkeypatch.setattr(app_main.uvicorn, "run", dont_serve)
    with running_client(tmp_path) as client:
        assert app_main.main(args) == 1
        error = capsys.readouterr().err
        assert "正在使用" in error
        assert client.get("/api/health").status_code == 200
    assert not (tmp_path / "data" / "backups-migration").exists()


def dont_serve(*args: object, **kwargs: object) -> None:
    """Stands in for ``uvicorn.run``: a start that was refused must not reach it."""
    pytest.fail("the server was started although the database could not be opened")


def v2_database(tmp_path: Path) -> Path:
    """A real v2 database (frozen fixture DDL) under ``tmp_path/data``."""
    path = tmp_path / "data" / "bookmarkflow.db"
    path.parent.mkdir(parents=True)
    schema = (Path(__file__).parent / "fixtures" / "schema_v2.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(path)
    try:
        conn.executescript(schema)
        conn.execute("PRAGMA user_version = 2")
        conn.execute(
            "INSERT INTO sources (kind, name, location, imported_at) "
            "VALUES ('html_file', 'sample', 'sample.html', '2026-01-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()
    return path


def db_version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def test_migrate_v2_option_upgrades_and_exits_without_serving(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = v2_database(tmp_path)
    monkeypatch.setattr(app_main, "app", build_test_app(tmp_path))
    monkeypatch.setattr(app_main.uvicorn, "run", dont_serve)
    assert app_main.main(["--migrate-v2"]) == 0
    out = capsys.readouterr().out
    assert db_version(path) == 3
    backups = list((tmp_path / "data" / "backups-migration").glob("*.db"))
    assert len(backups) == 1
    assert str(backups[0]) in out


def test_normal_start_on_a_v2_database_requests_explicit_migration(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = v2_database(tmp_path)
    monkeypatch.setattr(app_main, "app", build_test_app(tmp_path))
    monkeypatch.setattr(app_main.uvicorn, "run", dont_serve)
    assert app_main.main([]) == 1
    err = capsys.readouterr().err
    assert "启动失败" in err
    assert "--migrate-v2" in err
    assert db_version(path) == 2
    assert not (tmp_path / "data" / "backups-migration").exists()
