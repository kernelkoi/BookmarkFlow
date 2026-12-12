"""Keyword search: every word must hit, title hits rank first, wildcards are literal."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.library.resources import get_or_create_resource, list_resources
from app.services.library.sources import import_html_files
from app.services.library.workspace import add_item, create_folder
from app.services.search import search_resources

CHROME_EXPORT = "chrome_export.html"
FIREFOX_EXPORT = "firefox_export.html"


@contextmanager
def api_error(status: int, code: str) -> Iterator[None]:
    """The block must raise ``ApiError`` with this status and code."""
    with pytest.raises(ApiError) as caught:
        yield
    assert (caught.value.status_code, caught.value.code) == (status, code), caught.value.detail()


def store(db: Database, *pairs: tuple[str, str]) -> None:
    """Add a resource ``(url, title)`` for each pair, in one go and without audit entries."""
    with db.transaction() as conn:
        for url, title in pairs:
            get_or_create_resource(conn, url, title)


def ids(page) -> list[int]:
    return [row.id for row in page.items]


def test_search_needs_every_word_and_ignores_case_and_blanks(make_db):
    db = make_db()
    store(
        db,
        ("https://example.org/python", "Python 文档"),
        ("https://example.org/rust", "Rust 文档"),
        ("https://docs.example.org/guide", "Guide"),
        ("https://example.org/untitled", ""),
    )
    python, rust, guide, untitled = 1, 2, 3, 4

    def found(q: str) -> list[int]:
        return ids(search_resources(db, q))

    assert found("python") == [python]
    assert found("PYTHON") == [python]  # case does not matter
    assert found("  python \t\n ") == [python]  # nor surrounding blanks
    assert found("python python PYTHON") == [python]  # a repeated word counts once
    assert found("python docs") == []  # one word is missing: no match at all
    assert found("文档") == [rust, python]  # same hits, then the shorter title first
    assert found("guide docs") == [guide]  # one word from the title, one from the address
    assert found("https 文档") == [rust, python]
    assert found("nothing") == []
    assert found("untitled") == [untitled]  # an empty title still has its address


def test_search_ranks_title_hits_before_address_hits(make_db):
    db = make_db()
    store(
        db,
        ("https://example.org/guide/vue", "Notes"),  # both words in the address only
        ("https://example.org/guide", "vue"),  # "vue" in the title, "guide" in the address
        ("https://example.org/both", "vue guide"),  # both words in the title
    )
    address_only, one_title_hit, two_title_hits = 1, 2, 3
    page = search_resources(db, "guide vue")
    assert ids(page) == [two_title_hits, one_title_hit, address_only]
    assert (page.total, page.limit, page.offset) == (3, 20, 0)
    assert [row.title for row in page.items] == ["vue guide", "vue", "Notes"]


def test_search_breaks_ties_by_title_length_then_id(make_db):
    db = make_db()
    store(
        db,
        ("https://a.example.org/", "Rust by example"),  # 15 characters
        ("https://b.example.org/", "Go by example"),  # 13 characters
        ("https://c.example.org/", "Zig by examples"),  # 15 characters, like Rust's
    )
    page = search_resources(db, "by example")
    assert [row.title for row in page.items] == [
        "Go by example",  # shortest title
        "Rust by example",  # then the lower id among equal lengths
        "Zig by examples",
    ]


def test_search_without_words_lists_the_newest_first(make_db):
    db = make_db()
    store(
        db,
        ("https://example.org/a", "A"),
        ("https://example.org/b", "B"),
        ("https://example.org/c", "C"),
    )
    for blank in ("", "   ", "\n\t"):
        page = search_resources(db, blank)
        assert (page.total, page.limit) == (3, 20)
        assert ids(page) == [3, 2, 1]


def test_search_quotes_like_wildcards(make_db):
    db = make_db()
    store(
        db,
        ("https://example.org/100%25off", "百分之 hundred percent"),
        ("https://example.org/under_score", "a snake_case title"),
        ("https://example.org/back\\slash", "C:\\path\\to\\file"),
        ("https://example.org/plain", "Just words"),
        ("https://example.org/100off", "hundred percent without the sign"),
    )
    percent, under, slash, plain, no_sign = 1, 2, 3, 4, 5

    def found(q: str) -> list[int]:
        return ids(search_resources(db, q))

    # Unquoted, each of these would match every row.
    assert found("%") == [percent]
    assert found("_") == [under]
    assert found("\\") == [slash]
    assert found("100%") == [percent]  # a word may mix text and a wildcard
    assert found("%%") == []
    assert found("__") == []
    assert found("c:\\path") == [slash]
    # The words around the wildcard still have to match.
    assert found("% plain") == []
    assert found("just words") == [plain]
    # Both titles hit twice; the shorter one comes first.
    assert found("hundred percent") == [percent, no_sign]


def test_search_pages_and_clamps_the_limit(make_db):
    db = make_db()
    store(db, *((f"https://example.org/{number}", f"Item {number:02d}") for number in range(25)))
    default = search_resources(db, "item")
    assert (default.limit, default.total, len(default.items)) == (20, 25, 20)
    last = search_resources(db, "item", limit=10, offset=20)
    assert (last.total, last.limit, last.offset) == (25, 10, 20)
    assert [row.title for row in last.items] == [f"Item {number:02d}" for number in range(20, 25)]
    assert search_resources(db, "item", limit=0).limit == 1  # at least one row
    assert search_resources(db, "item", limit=1_000_000).limit == 500  # at most a page
    assert search_resources(db, "item", offset=-7).offset == 0
    assert search_resources(db, "item", offset=25).items == []
    assert search_resources(db, "absent", limit=99).total == 0
    # Through ``list_resources`` the same ranking serves pages of up to 500 rows.
    assert list_resources(db, q="item", limit=60).limit == 60
    assert list_resources(db, q="item", limit=600).limit == 500


def test_search_through_list_resources_keeps_the_filters(make_db, fixture_bytes):
    db = make_db()
    chrome = import_html_files(db, [(CHROME_EXPORT, fixture_bytes(CHROME_EXPORT))])[0].source_id
    firefox = import_html_files(db, [(FIREFOX_EXPORT, fixture_bytes(FIREFOX_EXPORT))])[0].source_id
    example = 1  # https://example.com/ is in both files; "Example 文档" is number 3
    add_item(db, 3)  # loose in the workspace
    dev, _ = create_folder(db, "开发")
    add_item(db, example, dev.id)
    # Every bookmark of a file matches "example". Among equal title hits the shorter
    # title comes first: "Example 文档" (10 characters), "Example Page", "Example Domain".
    assert ids(list_resources(db, q="example", source_id=chrome)) == [3, 4, 1, 2]
    # "Paper 7" matches through its address only, so it goes last.
    assert ids(list_resources(db, q="example", source_id=firefox)) == [5, 6, 1, 7]
    assert ids(list_resources(db, q="search", source_id=chrome)) == [2]
    assert ids(list_resources(db, q="example", in_workspace=True)) == [3, 1]
    # Without a title hit the shorter title "Paper 7" still comes before 'Search "a & b"'.
    assert ids(list_resources(db, q="example", in_workspace=False)) == [4, 5, 6, 7, 2]
    assert list_resources(db, q="example", source_id=firefox, in_workspace=True).items[0].id == 1
    with api_error(404, "source_not_found"):
        list_resources(db, q="example", source_id=99)


def test_search_filters_and_ranks_in_sql_on_a_large_library(make_db):
    db = make_db()
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (
                    f"https://example.org/{number}",
                    f"https://example.org/{number}",
                    f"Item {number}",
                    "2024-01-01T00:00:00Z",
                    "2024-01-01T00:00:00Z",
                )
                for number in range(30_000)
            ],
        )
    store(
        db,
        ("https://example.org/needle", " the haystack "),  # a hit in the address only
        ("https://example.org/stack", "Needle in the haystack"),  # a hit in the title
    )
    started = time.perf_counter()
    needle = search_resources(db, "needle")
    broad = search_resources(db, "item", limit=5)
    one = search_resources(db, "29999")
    elapsed = time.perf_counter() - started
    assert [row.title for row in needle.items] == ["Needle in the haystack", " the haystack "]
    # All 30,000 match "item"; the shortest titles come first, then the lower ids.
    assert (broad.total, [row.title for row in broad.items]) == (
        30_000,
        ["Item 0", "Item 1", "Item 2", "Item 3", "Item 4"],
    )
    assert [row.title for row in one.items] == ["Item 29999"]
    # One pass in SQL; reading and sorting the whole table in Python would not fit this.
    assert elapsed < 5.0, f"three searches over 30,000 rows took {elapsed:.2f} s"
