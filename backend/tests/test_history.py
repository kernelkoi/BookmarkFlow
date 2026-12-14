"""The history and the undo stack: last in, first out, and each inverse restores the data."""

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.audit import AuditEntry, list_history, undo, undo_top_id
from app.services.library.ordered_nodes import NodeRef
from app.services.library.resources import create_resource, delete_resource, update_resource
from app.services.library.sources import import_html_files, import_parsed, remove_source
from app.services.library.types import ParsedFolder, ParsedItem, ParsedSource
from app.services.library.workspace import (
    add_item,
    copy_resources,
    copy_source_folder,
    copy_source_structure,
    create_folder,
    delete_folder,
    move_folder,
    move_items,
    move_node,
    remove_items,
    rename_folder,
    update_folder,
)

CHROME_EXPORT = "chrome_export.html"
TABLES = ("sources", "folders", "items", "resources", "ws_folders", "ws_items")


def rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def snapshot(db: Database) -> dict[str, list[tuple]]:
    """Every row of every table that holds data, so an undo can be compared with it."""
    return {table: rows(db, f"SELECT * FROM {table} ORDER BY id") for table in TABLES}


def undo_once(db: Database) -> str:
    """Undo the newest operation and return its action."""
    top = undo_top_id(db)
    assert top is not None
    return undo(db, top).undone_action


def resource_id(db: Database, url: str, title: str = "") -> int:
    return create_resource(db, url, title)[0].id


def seed_source(db: Database, *roots: ParsedItem | ParsedFolder) -> int:
    parsed = ParsedSource(roots=list(roots))
    return import_parsed(
        db, parsed, kind="html_file", name="seed.html", location="seed.html"
    ).source_id


def assert_refused(db: Database, audit_id: int, status: int, code: str) -> None:
    with pytest.raises(ApiError) as caught:
        undo(db, audit_id)
    assert (caught.value.status_code, caught.value.code) == (status, code)


# ---------------------------------------------------------------- one inverse each


def test_undoing_a_new_folder_removes_it(make_db) -> None:
    db = make_db()
    before = snapshot(db)
    _, audit_id = create_folder(db, "开发")
    undo(db, audit_id)
    assert snapshot(db) == before


def test_undoing_a_rename_gives_the_old_name_back(make_db) -> None:
    db = make_db()
    folder, _ = create_folder(db, "开发")
    before = snapshot(db)
    rename_folder(db, folder.id, "前端")
    assert undo_once(db) == "ws_folder.rename"
    assert snapshot(db) == before


def test_undoing_a_move_puts_the_folder_back(make_db) -> None:
    db = make_db()
    first, _ = create_folder(db, "一")
    create_folder(db, "二")
    moving, _ = create_folder(db, "三")
    before = snapshot(db)
    move_folder(db, moving.id, first.id, position=0)
    assert undo_once(db) == "ws_folder.move"
    assert snapshot(db) == before


def test_undoing_a_deleted_folder_restores_its_items_and_subfolders(make_db) -> None:
    db = make_db()
    parent, _ = create_folder(db, "资料")
    child, _ = create_folder(db, "论文", parent_id=parent.id)
    add_item(db, resource_id(db, "https://example.com/paper", "论文"), child.id)
    add_item(db, resource_id(db, "https://example.com/other", "另一篇"), parent.id)
    before = snapshot(db)
    removed, _ = delete_folder(db, parent.id)
    assert removed == 2
    assert undo_once(db) == "ws_folder.delete"
    assert snapshot(db) == before


def test_delete_undo_restores_older_child_and_full_sibling_order(make_db) -> None:
    db = make_db()
    # The child folder gets the smaller id, so an id-ordered restore would fail.
    child, _ = create_folder(db, "子")
    parent, _ = create_folder(db, "父")
    add_item(db, resource_id(db, "https://example.com/loose", "散落"))
    later, _ = create_folder(db, "后来")
    move_node(
        db,
        NodeRef("folder", child.id),
        destination="inside",
        anchor=NodeRef("folder", parent.id),
        expected_parent_id=0,
        target_parent_id=parent.id,
    )
    add_item(db, resource_id(db, "https://example.com/in-child", "子里的"), child.id)
    add_item(db, resource_id(db, "https://example.com/in-parent", "父里的"), parent.id)
    assert child.id < parent.id and later.id > parent.id
    before = snapshot(db)
    removed, _ = delete_folder(db, parent.id)
    assert removed == 2
    assert undo_once(db) == "ws_folder.delete"
    # Folders come back parent before child, every mixed sibling slot is restored.
    assert snapshot(db) == before


def test_undoing_a_node_move_restores_the_mixed_order(make_db) -> None:
    db = make_db()
    first, _ = create_folder(db, "一")
    item, _ = add_item(db, resource_id(db, "https://example.com/a", "A"))
    second, _ = create_folder(db, "二")
    before = snapshot(db)
    move_node(
        db,
        NodeRef("folder", second.id),
        destination="before",
        anchor=NodeRef("folder", first.id),
        expected_parent_id=0,
        target_parent_id=0,
    )
    assert undo_once(db) == "ws_node.move"
    assert snapshot(db) == before
    assert item.item_id


def test_undoing_a_combined_patch_restores_name_and_place(make_db) -> None:
    db = make_db()
    first, _ = create_folder(db, "一")
    second, _ = create_folder(db, "二")
    add_item(db, resource_id(db, "https://example.com/a", "A"), first.id)
    before = snapshot(db)
    update_folder(db, first.id, name="一号", parent_id=second.id, position=0)
    assert undo_once(db) == "ws_folder.update"
    assert snapshot(db) == before


def test_undoing_a_faithful_copy_removes_duplicates_and_empty_folders(make_db) -> None:
    db = make_db()
    source_id = seed_source(
        db,
        ParsedFolder("空", []),
        ParsedFolder(
            "满",
            [
                ParsedItem("https://example.com/a", "A", "2020-01-01T00:00:00Z"),
                ParsedItem("https://example.com/a", "A again", "2020-01-02T00:00:00Z"),
            ],
        ),
    )
    before = snapshot(db)
    result = copy_source_structure(db, source_id, None, 0, expected_revision=1)
    assert result.folder_ids and len(result.added) == 2
    assert undo_once(db) == "ws_item.copy"
    assert snapshot(db) == before


def test_undoing_a_rename_beside_a_duplicate_folder_restores_the_name(make_db) -> None:
    db = make_db()
    source_id = seed_source(db, ParsedFolder("书签栏", []))
    copy_source_structure(db, source_id, None, 0, expected_revision=1)
    copy_source_structure(db, source_id, None, 0, expected_revision=1)
    duplicates = [row[0] for row in rows(db, "SELECT id FROM ws_folders ORDER BY id")]
    assert len(duplicates) == 2
    before = snapshot(db)
    rename_folder(db, duplicates[0], "改过的")
    assert undo_once(db) == "ws_folder.rename"
    assert snapshot(db) == before


def test_undoing_the_delete_of_one_duplicate_folder_puts_it_back(make_db) -> None:
    db = make_db()
    source_id = seed_source(db, ParsedFolder("书签栏", []))
    copy_source_structure(db, source_id, None, 0, expected_revision=1)
    copy_source_structure(db, source_id, None, 0, expected_revision=1)
    duplicates = [row[0] for row in rows(db, "SELECT id FROM ws_folders ORDER BY id")]
    assert len(duplicates) == 2
    before = snapshot(db)
    delete_folder(db, duplicates[0])
    assert undo_once(db) == "ws_folder.delete"
    assert snapshot(db) == before


def test_undoing_the_move_of_one_duplicate_item_puts_it_back(make_db) -> None:
    db = make_db()
    folder, _ = create_folder(db, "开发")
    target, _ = create_folder(db, "目标")
    source_id = seed_source(db, ParsedItem("https://example.com/a", "A"))
    copy_source_structure(db, source_id, None, folder.id, expected_revision=1)
    copy_source_structure(db, source_id, None, folder.id, expected_revision=1)
    items = [
        row[0]
        for row in rows(
            db,
            "SELECT id FROM ws_items WHERE folder_id = ? ORDER BY position, id",
            (folder.id,),
        )
    ]
    assert len(items) == 2
    before = snapshot(db)
    moved = move_items(db, [items[1]], target.id)
    assert moved.merged == 0
    assert undo_once(db) == "ws_item.move"
    assert snapshot(db) == before


def test_undoing_an_added_item_removes_only_that_item(make_db) -> None:
    db = make_db()
    folder, _ = create_folder(db, "开发")
    resource = resource_id(db, "https://example.com/a", "A")
    before = snapshot(db)
    item, audit_id = add_item(db, resource, folder.id)
    assert item.folder_id == folder.id
    undo(db, audit_id)
    assert snapshot(db) == before


def test_undoing_a_copy_removes_the_copies(make_db) -> None:
    db = make_db()
    folder, _ = create_folder(db, "开发")
    first = resource_id(db, "https://example.com/1", "一")
    second = resource_id(db, "https://example.com/2", "二")
    before = snapshot(db)
    result = copy_resources(db, [first, second], folder.id)
    assert (len(result.added), result.skipped_existing) == (2, 0)
    assert undo_once(db) == "ws_item.copy"
    assert snapshot(db) == before


def test_undoing_a_copy_from_a_source_removes_the_folders_it_built(make_db, fixture_bytes) -> None:
    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    before = snapshot(db)
    result = copy_source_folder(db, source_id, None, 0)
    assert result.added and result.skipped_existing == 0
    assert rows(db, "SELECT COUNT(*) FROM ws_folders")[0][0] > 0
    assert undo_once(db) == "ws_item.copy"
    assert snapshot(db) == before


def test_undoing_a_move_puts_the_items_back(make_db) -> None:
    db = make_db()
    source, _ = create_folder(db, "来源目录")
    target, _ = create_folder(db, "目标目录")
    first, _ = add_item(db, resource_id(db, "https://example.com/1", "一"), source.id)
    second, _ = add_item(db, resource_id(db, "https://example.com/2", "二"), source.id)
    before = snapshot(db)
    result = move_items(db, [first.item_id, second.item_id], target.id)
    assert len(result.moved) == 2
    assert undo_once(db) == "ws_item.move"
    assert snapshot(db) == before


def test_undoing_a_merged_move_brings_the_dropped_item_back(make_db) -> None:
    db = make_db()
    source, _ = create_folder(db, "来源目录")
    target, _ = create_folder(db, "目标目录")
    resource = resource_id(db, "https://example.com/dup", "重复")
    kept, _ = add_item(db, resource, target.id)
    moving, _ = add_item(db, resource, source.id)
    before = snapshot(db)
    assert move_items(db, [moving.item_id], target.id).merged == 1
    assert undo_once(db) == "ws_item.move"
    assert snapshot(db) == before
    assert kept.item_id


def test_undoing_a_removal_restores_the_items_and_their_orphan_resources(make_db) -> None:
    db = make_db()
    folder, _ = create_folder(db, "开发")
    item, _ = add_item(db, resource_id(db, "https://example.com/only", "只在工作区"))
    before = snapshot(db)
    result = remove_items(db, [item.item_id])
    assert result.removed == 1
    assert rows(db, "SELECT COUNT(*) FROM resources WHERE url_norm LIKE '%/only'") == [(0,)]
    assert undo_once(db) == "ws_item.remove"
    assert snapshot(db) == before
    assert folder.id


def test_undoing_a_created_resource_removes_it_again(make_db) -> None:
    db = make_db()
    folder, _ = create_folder(db, "开发")
    before = snapshot(db)
    create_resource(db, "https://example.com/new", "新的", folder.id)
    assert undo_once(db) == "resource.create"
    assert snapshot(db) == before


def test_undoing_a_resource_edit_writes_the_old_values_back(make_db) -> None:
    db = make_db()
    created = create_resource(db, "https://example.com/edit", "原标题")[0]
    before = snapshot(db)
    update_resource(db, created.id, title="新标题", url="https://example.com/edited")
    assert undo_once(db) == "resource.update"
    assert snapshot(db) == before


def test_undoing_a_deleted_resource_recreates_it(make_db) -> None:
    db = make_db()
    created = create_resource(db, "https://example.com/gone", "消失的")[0]
    add_item(db, created.id)
    before = snapshot(db)
    result = delete_resource(db, created.id)
    assert result.resource_deleted is True
    assert undo_once(db) == "resource.delete"
    assert snapshot(db) == before


def test_undoing_a_deleted_resource_a_source_still_has_keeps_the_resource(
    make_db, fixture_bytes
) -> None:
    db = make_db()
    import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])
    url = "https://example.com/"
    found = rows(db, "SELECT id FROM resources WHERE url_norm = ?", ("https://example.com/",))
    add_item(db, found[0][0])
    before = snapshot(db)
    result = delete_resource(db, found[0][0])
    assert result.resource_deleted is False
    assert undo_once(db) == "ws_item.remove"
    assert snapshot(db) == before
    assert url


def test_undoing_a_new_source_import_removes_the_source(make_db, fixture_bytes) -> None:
    db = make_db()
    before = snapshot(db)
    import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])
    assert undo_once(db) == "source.import"
    assert snapshot(db) == before


# ---------------------------------------------------------------- the rules of the stack


def test_only_the_newest_operation_can_be_undone(make_db) -> None:
    db = make_db()
    _, older = create_folder(db, "先建的")
    create_folder(db, "后建的")
    assert_refused(db, older, 409, "undo_not_top")


def test_undoing_twice_is_refused_and_undoing_further_back_works(make_db) -> None:
    db = make_db()
    first, first_audit = create_folder(db, "第一个")
    create_folder(db, "第二个")
    undo_once(db)  # undoes the second folder
    undo_once(db)  # and then the first one
    assert rows(db, "SELECT COUNT(*) FROM ws_folders") == [(0,)]
    assert_refused(db, first_audit, 409, "undo_unavailable")
    assert first.id


def test_an_undo_writes_no_new_history_entry(make_db) -> None:
    db = make_db()
    folder, audit_id = create_folder(db, "开发")
    rename_folder(db, folder.id, "前端")
    before = len(list_history(db))
    undo_once(db)
    history = list_history(db)
    assert len(history) == before
    assert history[0].undone_at is not None
    assert history[0].undoable is False
    assert history[1].id == audit_id


def test_an_unknown_entry_is_a_404(make_db) -> None:
    assert_refused(make_db(), 999, 404, "audit_not_found")


def test_an_operation_without_an_inverse_cannot_be_undone(make_db, fixture_bytes) -> None:
    db = make_db()
    source_id = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    remove_source(db, source_id)
    top = rows(db, "SELECT MAX(id) FROM audit_log")[0][0]
    assert undo_top_id(db) is None
    assert_refused(db, top, 409, "undo_unavailable")


def test_reimporting_a_source_empties_the_stack(make_db, fixture_bytes) -> None:
    db = make_db()
    import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])
    folder, old_audit = create_folder(db, "开发")
    import_html_files(db, [(CHROME_EXPORT, fixture_bytes("firefox_export.html"))])
    assert undo_top_id(db) is None
    assert_refused(db, old_audit, 409, "undo_unavailable")
    assert folder.id


def test_a_folder_that_gained_content_cannot_be_uncreated(make_db) -> None:
    db = make_db()
    resource = resource_id(db, "https://example.com/x", "x")
    folder, audit_id = create_folder(db, "开发")
    # Straight into the table: a service call would add a newer entry on top of the folder.
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO ws_items (folder_id, resource_id, added_at, position) "
            "VALUES (?, ?, NULL, 0)",
            (folder.id, resource),
        )
    before = snapshot(db)
    assert_refused(db, audit_id, 409, "undo_blocked")
    assert snapshot(db) == before


def test_the_history_is_the_newest_first_and_marks_what_can_be_undone(make_db) -> None:
    db = make_db()
    create_folder(db, "一")
    create_folder(db, "二")
    history = list_history(db)
    assert [entry.action for entry in history] == ["ws_folder.create", "ws_folder.create"]
    # Both carry undo data; only the newest one may actually be undone.
    assert [entry.undoable for entry in history] == [True, True]
    assert all(isinstance(entry, AuditEntry) and entry.actor == "user" for entry in history)
    assert undo_top_id(db) == history[0].id
    assert list_history(db, limit=1) == history[:1]


def test_undo_refuses_a_payload_without_a_version(make_db) -> None:
    """Every write path stamps UNDO_VERSION; an unversioned record is refused."""
    import json

    db = make_db()
    folder, audit_id = create_folder(db, "开发")
    with db.transaction() as conn:
        conn.execute(
            "UPDATE audit_log SET undo_json = ? WHERE id = ?",
            (json.dumps({"folder_id": folder.id}), audit_id),
        )
    assert_refused(db, audit_id, 409, "undo_unavailable")
    # The folder is still there: nothing was replayed.
    assert rows(db, "SELECT id, name FROM ws_folders") == [(folder.id, "开发")]
