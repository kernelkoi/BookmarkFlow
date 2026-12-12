"""The numbers of the workbench: totals, cross-source duplicates, storage and history."""

from app.db import Database
from app.services.library.resources import create_resource
from app.services.library.sources import import_html_files
from app.services.library.workspace import add_item, create_folder
from app.services.stats import StatsOut, workspace_stats


def rows(db: Database, sql: str, params: tuple = ()) -> list[tuple]:
    conn = db.connect()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def test_an_empty_library_reports_zeros_and_no_sources(make_db) -> None:
    db = make_db()
    stats = workspace_stats(db)
    assert isinstance(stats, StatsOut)
    assert (stats.resources, stats.workspace_items, stats.workspace_folders) == (0, 0, 0)
    assert stats.duplicates_cross_source == 0
    assert stats.sources == []
    assert stats.recent_history == []


def test_storage_is_the_size_of_the_database_file(make_db) -> None:
    db = make_db()
    assert workspace_stats(db).storage_bytes == db.path.stat().st_size


def test_imports_and_tidying_are_counted(make_db, fixture_bytes) -> None:
    db = make_db()
    import_html_files(
        db,
        [
            ("chrome_export.html", fixture_bytes("chrome_export.html")),
            ("firefox_export.html", fixture_bytes("firefox_export.html")),
        ],
    )
    folder, _ = create_folder(db, "开发")
    create_folder(db, "资料")
    ids = [row[0] for row in rows(db, "SELECT id FROM resources ORDER BY id")]
    for resource in ids[:2]:
        add_item(db, resource)
    add_item(db, ids[2], folder.id)

    stats = workspace_stats(db)

    assert stats.resources == rows(db, "SELECT COUNT(*) FROM resources")[0][0]
    assert (stats.workspace_items, stats.workspace_folders) == (3, 2)
    assert [source.name for source in stats.sources] == [
        "chrome_export.html",
        "firefox_export.html",
    ]


def test_only_a_resource_in_two_sources_counts_as_a_cross_source_duplicate(
    make_db, fixture_bytes
) -> None:
    db = make_db()
    import_html_files(db, [("chrome_export.html", fixture_bytes("chrome_export.html"))])
    assert workspace_stats(db).duplicates_cross_source == 0
    import_html_files(db, [("firefox_export.html", fixture_bytes("firefox_export.html"))])
    # example.com appears in both exports; the other bookmarks appear in one.
    assert workspace_stats(db).duplicates_cross_source == 1
    assert rows(
        db,
        "SELECT COUNT(*) FROM (SELECT resource_id FROM items GROUP BY resource_id "
        "HAVING COUNT(DISTINCT source_id) > 1)",
    ) == [(1,)]


def test_a_resource_repeated_inside_one_source_is_not_a_duplicate(make_db) -> None:
    from app.services.library.sources import import_parsed
    from app.services.library.types import ParsedItem, ParsedSource

    db = make_db()
    parsed = ParsedSource(
        roots=[
            ParsedItem(url="https://example.com/same", title="一"),
            ParsedItem(url="https://example.com/same", title="二"),
        ]
    )
    import_parsed(db, parsed, kind="html_file", name="one.html", location="one.html")
    stats = workspace_stats(db)
    assert (stats.resources, stats.duplicates_cross_source) == (1, 0)
    assert rows(db, "SELECT COUNT(*) FROM items") == [(2,)]


def test_the_recent_history_is_the_newest_ten(make_db) -> None:
    db = make_db()
    for number in range(12):
        create_folder(db, f"目录 {number}")
    stats = workspace_stats(db)
    assert len(stats.recent_history) == 10
    labels = [entry.label for entry in stats.recent_history]
    assert labels[:2] == ["新建目录 目录 11", "新建目录 目录 10"]
    assert [entry.id for entry in stats.recent_history] == sorted(
        (entry.id for entry in stats.recent_history), reverse=True
    )


def test_a_created_resource_counts_even_before_it_is_filed(make_db) -> None:
    db = make_db()
    create_resource(db, "https://example.com/unfiled", "未归档")
    assert workspace_stats(db).resources == 1
