"""Tests for page content keyword search: snippets, original sources, isolation, legacy search."""

from __future__ import annotations

from pathlib import Path

from app.db import Database
from app.services.search import search_resources
from app.services.web.content_search import search_page_content
from app.services.web.fetcher import RawResponse, SafeFetcher
from app.services.web.pages import fetch_resource_page
from app.settings import Settings

URL_1 = "https://example.com/sqlite"
URL_2 = "https://example.com/python"
PUBLIC_IP = "93.184.216.34"


def _seed_library(tmp_path: Path) -> tuple[Database, int, int]:
    settings = Settings(data_dir=tmp_path / "v4", insights_enabled=True)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    now = "2026-12-16T00:00:00Z"
    with db.transaction() as conn:
        s1 = int(
            conn.execute(
                "INSERT INTO sources (kind, name, location, profile, imported_at, item_count) "
                "VALUES ('html_file', 'Dev Bookmarks.html', 'Dev Bookmarks.html', '', ?, 2)",
                (now,),
            ).lastrowid
        )
        s2 = int(
            conn.execute(
                "INSERT INTO sources (kind, name, location, profile, imported_at, item_count) "
                "VALUES ('chrome', 'Chrome · Default', '/fake/chrome', 'Default', ?, 1)",
                (now,),
            ).lastrowid
        )
        r1 = int(
            conn.execute(
                "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
                "VALUES (?, ?, 'DB Notes', ?, ?)",
                (URL_1, URL_1, now, now),
            ).lastrowid
        )
        r2 = int(
            conn.execute(
                "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
                "VALUES (?, ?, 'Lang Notes', ?, ?)",
                (URL_2, URL_2, now, now),
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO items (source_id, folder_id, resource_id, original_title, position) "
            "VALUES (?, 0, ?, 'SQLite Origin 1', 0)",
            (s1, r1),
        )
        conn.execute(
            "INSERT INTO items (source_id, folder_id, resource_id, original_title, position) "
            "VALUES (?, 0, ?, 'SQLite Chrome Copy', 0)",
            (s2, r1),
        )
        conn.execute(
            "INSERT INTO items (source_id, folder_id, resource_id, original_title, position) "
            "VALUES (?, 0, ?, 'Python Docs', 1)",
            (s1, r2),
        )

    pages = {
        URL_1: (
            b"<title>SQLite Deep Dive</title>"
            b"<main><p>Use 100% WAL checkpoints safely.</p></main>"
        ),
        URL_2: (
            b"<title>Python 3.12</title>"
            b"<main><p>Type parameter syntax and dataclasses.</p></main>"
        ),
    }
    fetcher = SafeFetcher(
        allowed_urls=[URL_1, URL_2],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda req: RawResponse(200, {"Content-Type": "text/html"}, pages[req.url]),
    )
    fetch_resource_page(db, r1, fetcher, now_fn=lambda: 1_700_000_001)
    fetch_resource_page(db, r2, fetcher, now_fn=lambda: 1_700_000_002)
    return db, r1, r2


def test_content_search_returns_snippet_and_original_sources(tmp_path: Path) -> None:
    db, r1, _ = _seed_library(tmp_path)

    res = search_page_content(db, "checkpoints")
    assert res.total == 1
    assert len(res.hits) == 1
    hit = res.hits[0]
    assert hit.resource_id == r1
    assert "checkpoints" in hit.snippet.lower()
    assert len(hit.sources) == 2
    assert {s.source_name for s in hit.sources} == {"Dev Bookmarks.html", "Chrome · Default"}
    assert {s.original_title for s in hit.sources} == {"SQLite Origin 1", "SQLite Chrome Copy"}

    # Percent wildcard is escaped literally and does not match unrelated pages.
    pct = search_page_content(db, "100%")
    assert pct.total == 1 and pct.hits[0].resource_id == r1


def test_content_search_excludes_revoked_generations_and_preserves_legacy_search(
    tmp_path: Path,
) -> None:
    db, r1, r2 = _seed_library(tmp_path)

    # Legacy bookmark search still matches titles/URLs with unchanged contract.
    legacy = search_resources(db, "Notes")
    assert {item.id for item in legacy.items} == {r1, r2}

    # Changing URL detaches r1's snapshot; content search must no longer return it.
    with db.transaction() as conn:
        conn.execute(
            "UPDATE resources SET url = ?, url_norm = ? WHERE id = ?",
            ("https://example.com/moved", "https://example.com/moved", r1),
        )
    after = search_page_content(db, "checkpoints")
    assert after.total == 0
    assert after.hits == ()

    # Deleting r2 also hides its snapshot from content search.
    with db.transaction() as conn:
        conn.execute("DELETE FROM resources WHERE id = ?", (r2,))
    after_del = search_page_content(db, "dataclasses")
    assert after_del.total == 0
    assert after_del.hits == ()

    # Empty query returns empty result cleanly.
    empty = search_page_content(db, "   ")
    assert empty.total == 0 and empty.hits == ()
