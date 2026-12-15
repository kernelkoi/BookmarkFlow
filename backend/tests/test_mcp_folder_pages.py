"""Paged folder listing for MCP ``list_folders``: SQL traversal, paths and counts.

Every test builds a synthetic database under ``tmp_path`` and reads it through the real
service function, so the SQL ordering, recursive counting and path lookup are exercised
end to end.
"""

import asyncio
import sqlite3

import pytest

from app.db import Database
from app.errors import ApiError
from app.mcp.server import build_mcp_server
from app.services.library import sources
from app.services.library.folder_pages import FolderSummary, list_folder_page


def add_source(db: Database, name: str, location: str) -> int:
    with db.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO sources "
            "(kind, name, location, profile, imported_at, item_count, order_origin, revision) "
            "VALUES ('html_file', ?, ?, '', '2026-01-01T00:00:00Z', 0, 'input', 1)",
            (name, location),
        )
        return int(cursor.lastrowid)


def add_folder(
    conn: sqlite3.Connection,
    source_id: int,
    parent_id: int,
    name: str,
    position: int,
) -> int:
    cursor = conn.execute(
        "INSERT INTO folders (source_id, parent_id, name, position, external_id) "
        "VALUES (?, ?, ?, ?, '')",
        (source_id, parent_id, name, position),
    )
    return int(cursor.lastrowid)


def add_item(
    conn: sqlite3.Connection,
    source_id: int,
    folder_id: int,
    position: int,
    slug: str,
) -> int:
    url = f"https://example.com/{slug}"
    cursor = conn.execute(
        "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
        "VALUES (?, ?, ?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
        (url, url, slug),
    )
    resource_id = int(cursor.lastrowid)
    conn.execute(
        "INSERT INTO items (source_id, folder_id, resource_id, original_title, position) "
        "VALUES (?, ?, ?, ?, ?)",
        (source_id, folder_id, resource_id, slug, position),
    )
    return resource_id


def test_default_page_returns_fifty_folders_with_the_summary_fields(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "合成来源", "synthetic/default.html")
    with db.transaction() as conn:
        first = add_folder(conn, source_id, 0, "f000", 0)
        add_item(conn, source_id, first, 0, "first")
        for index in range(1, 60):
            add_folder(conn, source_id, 0, f"f{index:03d}", index)

    rows = list_folder_page(db, source_id, None, 0)

    assert len(rows) == 50
    assert all(isinstance(row, FolderSummary) for row in rows)
    assert [row.name for row in rows] == [f"f{index:03d}" for index in range(50)]
    assert rows[0] == FolderSummary(
        id=first,
        name="f000",
        path="f000",
        bookmark_count=1,
        source_id=source_id,
        source_name="合成来源",
    )
    assert rows[1].bookmark_count == 0
    assert {row.source_id for row in rows} == {source_id}
    assert {row.source_name for row in rows} == {"合成来源"}


def test_paths_counts_and_depth_first_order_skip_source_root_items(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "合成来源", "synthetic/tree.html")
    with db.transaction() as conn:
        root_a = add_folder(conn, source_id, 0, "A", 0)
        child_b = add_folder(conn, source_id, root_a, "B", 0)
        grandchild_c = add_folder(conn, source_id, child_b, "C", 0)
        child_e = add_folder(conn, source_id, root_a, "E", 1)
        root_d = add_folder(conn, source_id, 0, "D", 1)
        add_item(conn, source_id, root_a, 0, "a1")
        add_item(conn, source_id, root_a, 1, "a2")
        add_item(conn, source_id, child_b, 0, "b1")
        add_item(conn, source_id, grandchild_c, 0, "c1")
        add_item(conn, source_id, child_e, 0, "e1")
        for index in range(5):
            add_item(conn, source_id, 0, index, f"root-{index}")
        for index in range(3):
            add_item(conn, source_id, root_d, index, f"d-{index}")

    rows = list_folder_page(db, source_id, None, 0)

    assert [row.name for row in rows] == ["A", "B", "C", "E", "D"]
    assert [row.path for row in rows] == ["A", "A / B", "A / B / C", "A / E", "D"]
    # A's count includes B, C and E; the five bookmarks loose in the source root are excluded.
    assert [row.bookmark_count for row in rows] == [5, 2, 1, 1, 3]
    assert [row.id for row in rows] == [root_a, child_b, grandchild_c, child_e, root_d]


def test_siblings_sort_by_position_then_id_including_negative_positions(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "合成来源", "synthetic/siblings.html")
    with db.transaction() as conn:
        low = add_folder(conn, source_id, 0, "negative", -5)
        same_first = add_folder(conn, source_id, 0, "tie-first", 0)
        same_second = add_folder(conn, source_id, 0, "tie-second", 0)
        zero = add_folder(conn, source_id, 0, "zero", -1)
        high = add_folder(conn, source_id, 0, "positive", 3)
        tie_child = add_folder(conn, source_id, same_first, "tie-child", 0)

    rows = list_folder_page(db, source_id, None, 0)

    assert [row.id for row in rows] == [
        low,
        zero,
        same_first,
        tie_child,
        same_second,
        high,
    ]
    assert [row.name for row in rows] == [
        "negative",
        "zero",
        "tie-first",
        "tie-child",
        "tie-second",
        "positive",
    ]


def test_sources_are_ordered_by_id_and_each_tree_is_ordered_depth_first(make_db) -> None:
    db = make_db()
    first_source = add_source(db, "源一", "synthetic/one.html")
    second_source = add_source(db, "源二", "synthetic/two.html")
    with db.transaction() as conn:
        x = add_folder(conn, first_source, 0, "X", 0)
        x1 = add_folder(conn, first_source, x, "X1", 0)
        y = add_folder(conn, first_source, 0, "Y", 0)
        y1 = add_folder(conn, first_source, y, "Y1", 0)
        z = add_folder(conn, second_source, 0, "Z", 0)
        z1 = add_folder(conn, second_source, z, "Z1", 0)

    every = list_folder_page(db, None, None, 0)
    assert [row.id for row in every] == [x, x1, y, y1, z, z1]
    assert [row.source_id for row in every] == [first_source] * 4 + [second_source] * 2
    assert [row.source_name for row in every] == ["源一"] * 4 + ["源二"] * 2
    assert [row.path for row in every] == ["X", "X / X1", "Y", "Y / Y1", "Z", "Z / Z1"]

    only_second = list_folder_page(db, second_source, None, 0)
    assert [row.id for row in only_second] == [z, z1]


def test_limit_is_capped_at_five_hundred_and_invalid_values_are_empty(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "大来源", "synthetic/large.html")
    with db.transaction() as conn:
        for index in range(520):
            add_folder(conn, source_id, 0, f"f{index:03d}", index)

    default_page = list_folder_page(db, source_id, None, 0)
    assert len(default_page) == 50
    assert [row.name for row in default_page] == [f"f{index:03d}" for index in range(50)]

    capped = list_folder_page(db, source_id, 999, 0)
    assert len(capped) == 500
    assert [row.name for row in capped] == [f"f{index:03d}" for index in range(500)]

    tail = list_folder_page(db, source_id, 999, 500)
    assert [row.name for row in tail] == [f"f{index:03d}" for index in range(500, 520)]

    assert list_folder_page(db, source_id, 0, 0) == []
    assert list_folder_page(db, source_id, -1, 0) == []
    assert list_folder_page(db, source_id, 500, 1000) == []


def test_offset_is_normalized_and_out_of_sqlite_integer_range_is_empty(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "来源", "synthetic/offset.html")
    with db.transaction() as conn:
        for index in range(5):
            add_folder(conn, source_id, 0, f"f{index}", index)

    assert [row.name for row in list_folder_page(db, source_id, 2, -10)] == ["f0", "f1"]
    assert [row.name for row in list_folder_page(db, source_id, 10, -(10**30))] == [
        "f0",
        "f1",
        "f2",
        "f3",
        "f4",
    ]
    assert list_folder_page(db, source_id, None, 2**63) == []
    assert list_folder_page(db, source_id, None, 10**30) == []
    assert list_folder_page(db, source_id, None, 2**63 - 1) == []


def test_unknown_source_raises_even_when_the_page_would_be_empty(make_db) -> None:
    db = make_db()
    existing_empty = add_source(db, "空来源", "synthetic/empty.html")

    assert list_folder_page(db, existing_empty, None, 0) == []
    assert list_folder_page(db, existing_empty, 0, 0) == []
    assert list_folder_page(db, existing_empty, None, 2**63) == []

    for limit, offset in [(None, 0), (0, 0), (-5, 0), (10, 2**63), (10, 10**30)]:
        with pytest.raises(ApiError) as caught:
            list_folder_page(db, 999, limit, offset)
        assert caught.value.status_code == 404
        assert caught.value.code == "source_not_found"
        assert "999" in caught.value.message


def test_deep_tree_pages_reassemble_paths_and_recursive_counts(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "深层来源", "synthetic/deep.html")
    depth = 120
    names = [f"L{index:03d}" for index in range(depth)]
    folder_ids: list[int] = []
    with db.transaction() as conn:
        parent = 0
        for index, name in enumerate(names):
            folder_id = add_folder(conn, source_id, parent, name, 0)
            folder_ids.append(folder_id)
            if index % 5 == 0:
                add_item(conn, source_id, folder_id, 0, f"deep-{index}")
            parent = folder_id

    expected_counts = [
        sum(1 for marked in range(depth) if marked % 5 == 0 and marked >= index)
        for index in range(depth)
    ]
    page = list_folder_page(db, source_id, 10, 100)
    assert [row.id for row in page] == folder_ids[100:110]
    assert [row.path for row in page] == [
        " / ".join(names[: index + 1]) for index in range(100, 110)
    ]
    assert [row.bookmark_count for row in page] == expected_counts[100:110]

    walked: list[FolderSummary] = []
    offset = 0
    while True:
        chunk = list_folder_page(db, source_id, 25, offset)
        if not chunk:
            break
        walked.extend(chunk)
        offset += len(chunk)
    assert [row.id for row in walked] == folder_ids
    assert [row.bookmark_count for row in walked] == expected_counts


def test_paths_are_requested_only_for_folders_on_the_page(
    make_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = make_db()
    source_id = add_source(db, "大来源", "synthetic/page-only.html")
    with db.transaction() as conn:
        roots = [add_folder(conn, source_id, 0, f"r{index}", index) for index in range(80)]
        for root in roots[60:]:
            add_folder(conn, source_id, root, "child", 0)
            add_item(conn, source_id, root, 0, f"item-{root}")

    requested: list[list[int]] = []
    real_read_paths = sources.read_folder_paths

    def recording_read_paths(conn: sqlite3.Connection, folder_ids: list[int]) -> dict[int, str]:
        requested.append(list(folder_ids))
        return real_read_paths(conn, folder_ids)

    monkeypatch.setattr(sources, "read_folder_paths", recording_read_paths)
    rows = list_folder_page(db, source_id, 3, 1)

    assert requested == [[row.id for row in rows]]
    assert len(rows) == 3
    assert [row.name for row in rows] == ["r1", "r2", "r3"]
    assert [row.path for row in rows] == ["r1", "r2", "r3"]
    assert [row.bookmark_count for row in rows] == [0, 0, 0]
    # The children and the off-page roots are not requested or counted in Python.


def test_mcp_list_folders_defaults_to_fifty_and_passes_limit_and_offset(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "来源", "synthetic/mcp.html")
    with db.transaction() as conn:
        for index in range(60):
            add_folder(conn, source_id, 0, f"f{index:03d}", index)
    server = build_mcp_server(db)

    _, default = asyncio.run(server.call_tool("list_folders", {}))
    assert len(default["result"]) == 50
    assert [row["name"] for row in default["result"][:2]] == ["f000", "f001"]
    assert set(default["result"][0]) == {
        "id",
        "name",
        "path",
        "bookmark_count",
        "source_id",
        "source_name",
    }
    _, page = asyncio.run(server.call_tool("list_folders", {"limit": 5, "offset": 58}))
    assert [row["name"] for row in page["result"]] == ["f058", "f059"]


class _CountingRows:
    def __init__(self, cursor: sqlite3.Cursor, counter: list[int]) -> None:
        self._cursor = cursor
        self._counter = counter

    def __iter__(self):
        for row in self._cursor:
            self._counter[0] += 1
            yield row


class _CountingConnection:
    def __init__(self, conn: sqlite3.Connection, counter: list[int]) -> None:
        self._conn = conn
        self._counter = counter

    def execute(self, sql: str, parameters=()):
        return _CountingRows(self._conn.execute(sql, parameters), self._counter)


def test_paths_follow_ancestors_only_and_deep_trees_do_not_recurse(make_db) -> None:
    db = make_db()
    source_id = add_source(db, "大来源", "synthetic/ancestors.html")
    with db.transaction() as conn:
        for index in range(1500):
            add_folder(conn, source_id, 0, f"root{index:04d}", index)
        parent = 0
        chain: list[int] = []
        for index in range(1200):
            parent = add_folder(conn, source_id, parent, f"deep{index:04d}", 0)
            chain.append(parent)

    page = list_folder_page(db, source_id, 2, 1199)
    assert [row.name for row in page] == ["deep1198", "deep1199"]
    parts = page[1].path.split(" / ")
    assert len(parts) == 1200
    assert parts[0] == "deep0000" and parts[-1] == "deep1199"
    assert [row.bookmark_count for row in page] == [0, 0]

    counter = [0]
    with db.read_snapshot() as conn:
        proxy = _CountingConnection(conn, counter)
        paths = sources.read_folder_paths(proxy, [chain[-1]])  # type: ignore[arg-type]
    assert paths[chain[-1]] == " / ".join(f"deep{index:04d}" for index in range(1200))
    # Only the target and its 1199 ancestors are read, not the 1500 sibling roots.
    assert counter[0] == 1200
