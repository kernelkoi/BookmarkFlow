"""The shared ordered-node layer: mixed pages, scope checks and the legacy rank projection."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.library.chrome_reader import BrowserTarget
from app.services.library.ordered_nodes import (
    NodeRef,
    NodeRow,
    NodeScope,
    get_node,
    list_children,
    read_subtree,
)
from app.services.library.sources import import_browser_targets, import_html_files
from app.services.library.types import ParsedItem
from tests.app_helpers import running_client

CHROME_DEFAULT = "chrome_default.json"
LOCAL_STATE = "local_state.json"

# A parent whose bookmark and folder ids both start at 1: item Alpha gets id 1,
# the folder gets id 1 too, and item Beta gets id 2. Their mixed positions are 0, 1, 2.
MIXED_HTML = b"""<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE>
<H1>Bookmarks</H1>
<DL><p>
    <DT><A HREF="https://alpha.example/" ADD_DATE="1700000001">Alpha</A>
    <DT><H3 ADD_DATE="1700000002">Middleware</H3>
    <DL><p>
    </DL><p>
    <DT><A HREF="https://beta.example/" ADD_DATE="1700000003">Beta</A>
</DL><p>
"""


@contextmanager
def api_error(status: int, code: str) -> Iterator[None]:
    """The block must raise ``ApiError`` with this status and code."""
    with pytest.raises(ApiError) as caught:
        yield
    assert (caught.value.status_code, caught.value.code) == (status, code)


def rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def source_scope(source_id: int) -> NodeScope:
    return NodeScope(kind="source", source_id=source_id)


def get_row(db: Database, scope: NodeScope, ref: NodeRef) -> NodeRow:
    conn = db.connect()
    try:
        return get_node(conn, scope, ref)
    finally:
        conn.close()


def install_chrome(db: Database, make_browser, fixture_bytes) -> None:
    make_browser(
        db.settings.browser_base_dir,
        "chrome",
        {"Default": fixture_bytes(CHROME_DEFAULT)},
        json.loads(fixture_bytes(LOCAL_STATE)),
    )


def folder_id(db: Database, source_id: int, name: str) -> int:
    found = rows(
        db,
        "SELECT id FROM folders WHERE source_id = ? AND name = ? ORDER BY id",
        (source_id, name),
    )
    assert found, name
    return found[0][0]


# ------------------------------------------------------------------ mixed pages and ranks


def test_mixed_pages_and_legacy_ranks_do_not_alias_node_ids(
    make_db: Callable[[], Database], tmp_path: Path
) -> None:
    db = make_db()
    source_id = import_html_files(db, [("mixed.html", MIXED_HTML)])[0].source_id
    scope = source_scope(source_id)

    first = list_children(db, scope, 0, limit=1, offset=0)
    second = list_children(db, scope, 0, limit=1, offset=1)
    assert (first.total, second.total) == (3, 3)
    assert [(row.ref.kind, row.ref.id) for row in first.items] == [("bookmark", 1)]
    assert [(row.ref.kind, row.ref.id) for row in second.items] == [("folder", 1)]
    # The same numeric id belongs to two different nodes; (kind, id) is the identity.
    assert first.items[0].ref.id == second.items[0].ref.id == 1
    assert {first.items[0].ref.kind, second.items[0].ref.kind} == {"bookmark", "folder"}

    whole = list_children(db, scope, 0, limit=10)
    assert [(row.ref.kind, row.ref.id, row.position) for row in whole.items] == [
        ("bookmark", 1, 0),
        ("folder", 1, 1),
        ("bookmark", 2, 2),
    ]
    assert (whole.order_fidelity, whole.revision) == ("original", 1)

    # A folder row carries only folder fields; a bookmark row keeps the input fields.
    folder = get_row(db, scope, NodeRef(kind="folder", id=1))
    assert (folder.title, folder.root_kind, folder.resource_id) == ("Middleware", None, None)
    assert (folder.url, folder.original_title, folder.original_url) == (None, None, None)
    alpha = get_row(db, scope, NodeRef(kind="bookmark", id=1))
    assert (alpha.title, alpha.original_title) == ("Alpha", "Alpha")
    assert (alpha.original_url, alpha.url, alpha.resource_id) == (
        "https://alpha.example/",
        "https://alpha.example/",
        1,
    )

    # The old item list projects the same-type unfiltered rank, not the mixed position.
    with running_client(tmp_path) as client:
        files = [("files", ("mixed.html", MIXED_HTML, "text/html"))]
        assert client.post("/api/sources/import-html", files=files).status_code == 200
        page = client.get("/api/sources/1/items", params={"q": "Beta"}).json()
        assert [(row["original_title"], row["position"]) for row in page["items"]] == [("Beta", 1)]
        page = client.get("/api/sources/1/items").json()
        assert [(row["original_title"], row["position"]) for row in page["items"]] == [
            ("Alpha", 0),
            ("Beta", 1),
        ]
        # The mixed positions are still 0, 1, 2 in storage.
        assert rows(db, "SELECT position FROM items ORDER BY position") == [(0,), (2,)]


# ------------------------------------------------------------ scope and revision checks


def test_wrong_scope_and_stale_source_revision_are_rejected(
    make_db: Callable[[], Database], make_browser, fixture_bytes
) -> None:
    db = make_db()
    install_chrome(db, make_browser, fixture_bytes)
    chrome = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    chrome_scope = source_scope(chrome.source_id)
    bar = folder_id(db, chrome.source_id, "书签栏")

    other = import_html_files(db, [("other.html", MIXED_HTML)])[0].source_id
    foreign_folder = folder_id(db, other, "Middleware")

    # A folder of another source, or a workspace folder id, is not a parent of this scope.
    with api_error(404, "node_not_found"):
        list_children(db, chrome_scope, foreign_folder)
    with api_error(404, "node_not_found"):
        list_children(db, NodeScope(kind="workspace"), bar)
    with api_error(404, "node_not_found"):
        get_row(db, chrome_scope, NodeRef(kind="folder", id=foreign_folder))
    with api_error(404, "node_not_found"):
        get_row(db, chrome_scope, NodeRef(kind="bookmark", id=999))

    # The shared reader returns mixed nodes, and every item knows its resource.
    conn = db.connect()
    try:
        nodes = read_subtree(conn, chrome_scope, bar)
        with api_error(404, "node_not_found"):
            read_subtree(conn, chrome_scope, foreign_folder)
    finally:
        conn.close()
    assert [type(node).__name__ for node in nodes] == [
        "ParsedItem",
        "ParsedFolder",
        "ParsedItem",
    ]
    assert all(isinstance(node, ParsedItem) and node.resource_id for node in nodes[::2])

    # A re-import keeps the folder id through its GUID, but the old revision is stale.
    before = get_row(db, chrome_scope, NodeRef(kind="folder", id=bar))
    assert list_children(db, chrome_scope, 0, expected_revision=1).revision == 1
    again = import_browser_targets(db, [BrowserTarget("chrome", "Default")])[0]
    assert again.replaced is True
    assert rows(
        db, "SELECT revision FROM sources WHERE id = ?", (chrome.source_id,)
    ) == [(2,)]
    assert get_row(db, chrome_scope, NodeRef(kind="folder", id=bar)).title == before.title
    with api_error(409, "source_snapshot_changed"):
        list_children(db, chrome_scope, 0, expected_revision=1)
    assert list_children(db, chrome_scope, 0, expected_revision=2).revision == 2

    # A legacy source (v2 projection) has no revision: any expected value is a mismatch.
    with db.transaction() as conn:
        conn.execute(
            "UPDATE sources SET order_origin = 'legacy', revision = NULL WHERE id = ?",
            (other,),
        )
    legacy = list_children(db, source_scope(other), 0)
    assert (legacy.order_fidelity, legacy.revision) == ("legacy", None)
    with api_error(409, "source_snapshot_changed"):
        list_children(db, source_scope(other), 0, expected_revision=1)
