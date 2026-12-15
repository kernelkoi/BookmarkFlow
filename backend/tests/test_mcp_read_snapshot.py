"""A WAL commit between statements must not split one lookup into two snapshots."""

import asyncio
import sqlite3

import pytest

from app.mcp.server import build_mcp_server
from app.services.library.folder_pages import list_folder_page
from app.services.library.resources import (
    find_resource,
    get_resource,
    get_resource_details,
    list_resources,
)
from app.services.library.sources import import_html_files

URL = "https://example.com/snapshot"
BOOKMARKS = f"""<!DOCTYPE NETSCAPE-Bookmark-file-1>
<DL><p><DT><H3>Before folder</H3><DL><p>
<DT><A HREF="{URL}">Needle title</A></DL><p></DL><p>
""".encode()
RENAMED = (
    "UPDATE folders SET name = 'After folder'",
    "UPDATE resources SET title = 'After title'",
)


@pytest.fixture
def library(make_db):
    db = make_db()
    import_html_files(db, [("synthetic.html", BOOKMARKS)])
    return db


def commit_after_statement(monkeypatch, db, match, statements=RENAMED):
    """Let a separate real WAL writer commit exactly once, mid-read."""
    connect = sqlite3.connect
    committed = []

    class InterleavedConnection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            cursor = super().execute(sql, parameters)
            if not committed and match(sql):
                with connect(db.path) as writer:
                    for statement in statements:
                        writer.execute(statement)
                writer.close()
                committed.append(True)
            return cursor

    def instrumented_connect(*args, **kwargs):
        return connect(*args, factory=InterleavedConnection, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", instrumented_connect)
    return committed


@pytest.mark.parametrize("batch", [False, True])
def test_occurrences_and_folder_paths_share_a_snapshot(library, monkeypatch, batch):
    def lookup():
        return get_resource_details(library, [1])[1] if batch else get_resource(library, 1)

    committed = commit_after_statement(
        monkeypatch, library, lambda sql: "i.original_title" in sql and "JOIN sources" in sql
    )

    detail = lookup()

    assert committed
    assert (detail.title, detail.occurrences[0].folder_path) == ("Needle title", "Before folder")
    fresh = lookup()
    assert (fresh.title, fresh.occurrences[0].folder_path) == ("After title", "After folder")


def test_lookup_by_address_and_detail_share_a_snapshot(library, monkeypatch):
    committed = commit_after_statement(
        monkeypatch, library, lambda sql: "WHERE url_norm = ?" in sql
    )

    detail = find_resource(library, URL)

    assert committed
    assert detail is not None
    assert (detail.title, detail.occurrences[0].folder_path) == ("Needle title", "Before folder")
    assert find_resource(library, URL).title == "After title"


def test_mcp_search_hit_and_detail_share_a_snapshot(library, monkeypatch):
    server = build_mcp_server(library)
    committed = commit_after_statement(monkeypatch, library, lambda sql: " AS title_hits" in sql)

    _, result = asyncio.run(server.call_tool("search_bookmarks", {"query": "Needle"}))

    assert committed
    [hit] = result["result"]
    assert hit["title"] == "Needle title"
    assert hit["folders"] == ["Before folder"]
    _, fresh = asyncio.run(server.call_tool("search_bookmarks", {"query": "Needle"}))
    assert fresh["result"] == []


def test_folder_page_counts_and_paths_share_a_snapshot(library, monkeypatch):
    committed = commit_after_statement(
        monkeypatch,
        library,
        lambda sql: "WITH RECURSIVE subtree" in sql,
        (
            "UPDATE folders SET name = 'After folder'",
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES ('https://example.com/new', 'https://example.com/new', 'New', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
            "INSERT INTO items (source_id, folder_id, resource_id, original_title, position) "
            "SELECT 1, 1, id, 'New', 1 FROM resources "
            "WHERE url_norm = 'https://example.com/new'",
        ),
    )

    rows = list_folder_page(library, None, None, 0)

    assert committed
    assert [(row.name, row.path, row.bookmark_count) for row in rows] == [
        ("Before folder", "Before folder", 1)
    ]
    fresh = list_folder_page(library, None, None, 0)
    assert [(row.name, row.path, row.bookmark_count) for row in fresh] == [
        ("After folder", "After folder", 2)
    ]


def test_resource_search_rows_and_source_names_share_a_snapshot(library, monkeypatch):
    committed = commit_after_statement(
        monkeypatch,
        library,
        lambda sql: " AS title_hits" in sql,
        (
            "UPDATE resources SET title = 'After title'",
            "UPDATE sources SET name = 'After source'",
        ),
    )

    page = list_resources(library, q="Needle")

    assert committed
    assert [(row.title, row.source_names) for row in page.items] == [
        ("Needle title", ["synthetic.html"])
    ]
    fresh = list_resources(library, q="Needle")
    assert fresh.items == []
