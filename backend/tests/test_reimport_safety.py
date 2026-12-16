"""Re-import regressions at the public service boundary, using synthetic files only."""

import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.backup import restore_backup
from app.services.library import sources
from app.services.library.chrome_reader import BrowserTarget
from app.services.library.sources import import_browser_targets, import_html_files

_TARGETS = [BrowserTarget("chrome", "Default")]
_ROOT = "aaaaaaaa-0000-4000-8000-000000000001"
_CHANGED = "aaaaaaaa-0000-4000-8000-000000000002"
_GOOD = {"type": "url", "name": "keep", "url": "https://example.com/keep"}
_HTML = b'<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><DT><A HREF="https://example.com/">ok</A></DL>'
_EMPTY_FOLDER = b"<DL><DT><H3>empty</H3><DL></DL></DL>"


def _profile(children: object, guid: str = _ROOT) -> dict:
    bar = {"type": "folder", "name": "bar", "guid": guid, "children": children}
    return {"roots": {"bookmark_bar": bar}}


def _snapshot(db: Database) -> list[str]:
    with db.read_snapshot() as conn:
        return list(conn.iterdump())


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize(
    "filtered",
    [
        b"<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><DT><H3>folder</H3><DL>"
        b'<DT><A HREF="data:invalid">bad</A></DL></DL>',
        b"<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><DT><A>missing href</A></DL>",
        b'<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><DT><A HREF="http://[">bad</A></DL>',
    ],
    ids=["filtered-in-folder", "no-href", "invalid-url"],
)
def test_filtered_html_does_not_erase_a_mirror_or_partially_import(make_db, allow, filtered):
    db = make_db()
    assert import_html_files(db, [("keep.html", _HTML)])[0].items == 1
    before = _snapshot(db)
    with pytest.raises(ApiError) as error:
        import_html_files(
            db, [("first.html", _HTML), ("keep.html", filtered)], allow_empty_replace=allow
        )
    assert error.value.code == "invalid_source_structure"
    assert _snapshot(db) == before
    assert not list(db.backups_dir.glob("*.db"))


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.parametrize(
    "children",
    [
        [{"type": "url", "name": "bad", "url": "data:invalid"}],
        "not-an-array",
        [{"type": "folder", "name": "missing children"}, _GOOD],
        [{"type": "separator"}, "not-a-node"],
    ],
    ids=["filtered", "malformed", "broken-subfolder", "only-bad-nodes"],
)
def test_corrupt_or_filtered_chrome_does_not_erase_a_mirror(make_db, make_browser, children, allow):
    db = make_db()
    root = make_browser(db.settings.browser_base_dir, "chrome", {"Default": _profile([_GOOD])})
    assert import_browser_targets(db, _TARGETS)[0].items == 1
    before = _snapshot(db)
    raw = json.dumps(_profile(children)).encode()
    path = root / "Default" / "Bookmarks"
    path.write_bytes(raw)
    with pytest.raises(ApiError) as error:
        import_browser_targets(db, _TARGETS, allow_empty_replace=allow)
    assert error.value.code == "invalid_source_structure"
    assert _snapshot(db) == before
    assert path.read_bytes() == raw
    assert not list(db.backups_dir.glob("*.db"))


def test_mixed_chrome_nodes_keep_valid_bookmarks_and_skip_counts(make_db, make_browser):
    db = make_db()
    root = make_browser(db.settings.browser_base_dir, "chrome", {"Default": _profile([_GOOD])})
    assert import_browser_targets(db, _TARGETS)[0].items == 1
    raw = json.dumps(_profile([{"type": "separator"}, _GOOD, {"type": "url"}])).encode()
    path = root / "Default" / "Bookmarks"
    path.write_bytes(raw)
    report = import_browser_targets(db, _TARGETS)[0]
    assert report.ok and report.replaced and report.items == 1
    assert report.skipped == {"unknown_type": 1, "empty_url": 1}
    assert path.read_bytes() == raw


def test_empty_folder_requires_confirmation_and_the_backup_restores_exactly(make_db):
    db = make_db()
    files = [("keep.html", _EMPTY_FOLDER)]
    # Folder-only sources remain legal until they would remove real bookmarks.
    assert import_html_files(db, files)[0].folders == 1
    assert import_html_files(db, files)[0].replaced
    assert import_html_files(db, [("keep.html", _HTML)])[0].items == 1
    before = _snapshot(db)
    archives = set(db.backups_dir.glob("*.db"))
    with pytest.raises(ApiError) as error:
        import_html_files(db, files)
    assert (error.value.status_code, error.value.code) == (
        409,
        "empty_replace_requires_confirmation",
    )
    assert _snapshot(db) == before
    assert set(db.backups_dir.glob("*.db")) == archives
    report = import_html_files(db, files, allow_empty_replace=True)[0]
    assert (report.replaced, report.items, report.folders) == (True, 0, 1)
    after = _snapshot(db)
    assert before != after
    (archive,) = set(db.backups_dir.glob("*-before-reimport.db")) - archives
    digest = hashlib.sha256(archive.read_bytes()).digest()
    safety = restore_backup(db.path, db.backups_dir, archive)
    assert safety.name.endswith("-before-restore.db")
    assert hashlib.sha256(archive.read_bytes()).digest() == digest
    with closing(sqlite3.connect(safety.as_uri() + "?mode=ro", uri=True)) as conn:
        assert list(conn.iterdump()) == after
    db.init_schema()
    assert _snapshot(db) == before


def test_empty_guard_rechecks_a_source_changed_after_preflight(make_db, monkeypatch):
    db = make_db()
    files = [("keep.html", _EMPTY_FOLDER)]
    assert import_html_files(db, files)[0].folders == 1
    preflight = sources._preflight_replacements

    def insert_between(*args, **kwargs):
        preflight(*args, **kwargs)
        sources.import_parsed(
            db,
            sources.parse_bookmark_html(_HTML),
            kind="html_file",
            name="keep.html",
            location="keep.html",
        )

    monkeypatch.setattr(sources, "_preflight_replacements", insert_between)
    report = import_html_files(db, files)[0]
    assert not report.ok and report.error_code == "empty_replace_requires_confirmation"
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert conn.execute("SELECT revision FROM sources").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 2
    assert len(list(db.backups_dir.glob("*.db"))) == 1


def test_permanent_root_cannot_be_reused_as_its_own_child(make_db, make_browser):
    db = make_db()
    root = make_browser(db.settings.browser_base_dir, "chrome", {"Default": _profile([_GOOD])})
    first = import_browser_targets(db, _TARGETS)[0]
    assert first.items == 1
    with db.read_snapshot() as conn:
        root_id = conn.execute("SELECT id FROM folders").fetchone()[0]
    child = {"type": "folder", "name": "child", "guid": _ROOT, "children": [_GOOD]}
    raw = json.dumps(_profile([child], _CHANGED)).encode()
    path = root / "Default" / "Bookmarks"
    path.write_bytes(raw)
    report = import_browser_targets(db, _TARGETS)[0]
    assert report.ok and report.replaced and report.source_id == first.source_id
    assert (report.folders, report.items) == (2, 1)
    with db.read_snapshot() as conn:
        folders = conn.execute(
            "SELECT id, parent_id, name, root_kind, external_guid FROM folders ORDER BY id"
        ).fetchall()
        assert len(folders) == 2
        assert tuple(folders[0]) == (root_id, 0, "bar", "bookmark_bar", _CHANGED)
        assert tuple(folders[1])[1:] == (root_id, "child", None, _ROOT)
        assert conn.execute("SELECT folder_id FROM items").fetchone()[0] == folders[1][0]
    assert path.read_bytes() == raw


def test_root_child_guid_swap_and_reverse_preserve_only_stable_identities(make_db, make_browser):
    db = make_db()
    item = dict(_GOOD, guid="aaaaaaaa-0000-4000-8000-000000000003")

    def snapshot(root_guid, child_guid):
        child = {"type": "folder", "name": "child", "guid": child_guid, "children": [item]}
        return json.dumps(_profile([child], root_guid)).encode()

    original = snapshot(_ROOT, _CHANGED)
    base = make_browser(db.settings.browser_base_dir, "chrome", {"Default": original})
    path = base / "Default" / "Bookmarks"
    assert import_browser_targets(db, _TARGETS)[0].folders == 2
    with db.read_snapshot() as conn:
        root_id = conn.execute("SELECT id FROM folders WHERE parent_id = 0").fetchone()[0]
        item_id, child_id = conn.execute("SELECT id, folder_id FROM items").fetchone()
    used = {root_id, child_id}
    for raw in [snapshot(_CHANGED, _ROOT), original]:
        path.write_bytes(raw)
        report = import_browser_targets(db, _TARGETS)[0]
        assert report.ok and (report.folders, report.items) == (2, 1)
        with db.read_snapshot() as conn:
            assert (
                conn.execute("SELECT id FROM folders WHERE parent_id = 0").fetchone()[0] == root_id
            )
            child_id = conn.execute(
                "SELECT id FROM folders WHERE parent_id = ?", (root_id,)
            ).fetchone()[0]
            assert child_id not in used
            used.add(child_id)
            assert tuple(conn.execute("SELECT id, folder_id FROM items").fetchone()) == (
                item_id,
                child_id,
            )
        assert path.read_bytes() == raw


def test_new_permanent_root_does_not_take_an_ordinary_folders_id(make_db, make_browser):
    db = make_db()
    child = {"type": "folder", "name": "ordinary", "guid": _CHANGED, "children": [_GOOD]}
    base = make_browser(db.settings.browser_base_dir, "chrome", {"Default": _profile([child])})
    assert import_browser_targets(db, _TARGETS)[0].folders == 2
    with db.read_snapshot() as conn:
        prior = {r[0] for r in conn.execute("SELECT id FROM folders")}
    other = _profile([_GOOD], _CHANGED)["roots"]["bookmark_bar"]
    raw = json.dumps({"roots": {"other": other}}).encode()
    path = base / "Default" / "Bookmarks"
    path.write_bytes(raw)
    assert import_browser_targets(db, _TARGETS)[0].items == 1
    with db.read_snapshot() as conn:
        (folder,) = conn.execute("SELECT id, parent_id, root_kind FROM folders")
        assert folder[0] not in prior and tuple(folder)[1:] == (0, "other")
        assert conn.execute("SELECT folder_id FROM items").fetchone()[0] == folder[0]
    assert path.read_bytes() == raw


def test_ambiguous_old_identities_do_not_choose_arbitrary_winners(make_db, make_browser):
    db = make_db()
    child = {"type": "folder", "name": "F", "guid": _CHANGED, "children": [_GOOD]}
    data = _profile([child, {"type": "folder", "children": [_GOOD]}])
    base = make_browser(db.settings.browser_base_dir, "chrome", {"Default": data})
    first = import_browser_targets(db, _TARGETS)[0]
    assert first.ok and first.items == 2
    with db.transaction() as conn:
        conn.execute("UPDATE folders SET external_guid = ? WHERE root_kind IS NULL", (_CHANGED,))
        conn.execute("UPDATE items SET external_guid = 'duplicated'")
        conn.execute(
            "INSERT INTO folders (source_id, name, root_kind) VALUES (?, 'extra', 'bookmark_bar')",
            (first.source_id,),
        )
        old_folders = {r[0] for r in conn.execute("SELECT id FROM folders")}
        old_items = {r[0] for r in conn.execute("SELECT id FROM items")}
    child["children"] = [dict(_GOOD, guid="duplicated")]
    (base / "Default" / "Bookmarks").write_bytes(json.dumps(data).encode())
    report = import_browser_targets(db, _TARGETS)[0]
    assert report.ok and report.replaced
    with db.read_snapshot() as conn:
        assert old_folders.isdisjoint(r[0] for r in conn.execute("SELECT id FROM folders"))
        assert old_items.isdisjoint(r[0] for r in conn.execute("SELECT id FROM items"))


@pytest.mark.parametrize(
    "node",
    [b'<DT><A HREF="https://example.com/">a</A>', b"<DT><H3>b</H3><DL></DL>"],
    ids=["items", "folders"],
)
def test_reimport_chunks_stale_ids_under_sqlite_parameter_limit(make_db, monkeypatch, node):
    db = make_db()
    connect = db.connect

    def limited() -> sqlite3.Connection:
        conn = connect()
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 500)
        return conn

    monkeypatch.setattr(db, "connect", limited)
    first = import_html_files(db, [("big.html", b"<DL>" + node * 1001 + b"</DL>")])[0]
    assert first.ok and first.items + first.folders == 1001
    report = import_html_files(db, [("big.html", _HTML)])[0]
    assert report.ok and report.replaced and report.source_id == first.source_id
    with db.read_snapshot() as conn:
        assert conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert conn.execute("SELECT original_title FROM items").fetchone()[0] == "ok"
        assert conn.execute("SELECT revision FROM sources").fetchone()[0] == 2
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_a_late_delete_failure_rolls_back_prior_chunks_and_the_audit(make_db):
    db = make_db()
    node = b'<DT><A HREF="https://example.com/kept">kept</A>'
    assert import_html_files(db, [("big.html", b"<DL>" + node * 1001 + b"</DL>")])[0].items == 1001
    with db.transaction() as conn:
        conn.execute(
            "CREATE TRIGGER fail_after_a_chunk BEFORE DELETE ON items "
            "WHEN (SELECT COUNT(*) FROM items) < 450 "
            "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
    before = _snapshot(db)
    report = import_html_files(db, [("big.html", _HTML)])[0]
    assert not report.ok and report.error_code == "import_failed"
    assert report.error == "synthetic failure"
    assert _snapshot(db) == before
