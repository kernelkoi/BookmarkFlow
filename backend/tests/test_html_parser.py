"""Netscape bookmark HTML parsing: nesting, titles, dates, encodings and skip counts."""

import pytest

from app.services.library.html_parser import decode_bookmark_html, parse_bookmark_html
from app.services.library.types import ParsedFolder, ParsedItem, ParsedNode, fold_whitespace

Bookmark = tuple[str, str, str, str | None]  # (folder path, title, url, added_at)

BOOKMARKLET = "javascript:(function(){var%20n=1>0;if(n){alert('%3Chello%3E')}})()"


def flatten(nodes: list[ParsedNode], path: str = "") -> list[Bookmark]:
    """Document order; folders are joined with " / " so a "/" inside a name stays visible."""
    rows: list[Bookmark] = []
    for node in nodes:
        if isinstance(node, ParsedFolder):
            rows.extend(flatten(node.children, f"{path} / {node.name}" if path else node.name))
        else:
            rows.append((path, node.title, node.url, node.added_at))
    return rows


def folder_names(nodes: list[ParsedNode]) -> list[str]:
    return [node.name for node in nodes if isinstance(node, ParsedFolder)]


def test_bookmarks_outside_a_folder_land_in_roots() -> None:
    source = parse_bookmark_html(b'<DL><p><DT><A HREF="https://example.org/root">root</A></DL>')
    assert source.roots == [ParsedItem(url="https://example.org/root", title="root", original_url="https://example.org/root")]


def test_three_levels_of_nesting_and_slashes_in_folder_names() -> None:
    source = parse_bookmark_html(
        '<DL><p>'
        '<DT><H3 ADD_DATE="1700000033">Front/End</H3>'
        "<DL><p>"
        '<DT><H3 ADD_DATE="1700000034">Router/Deep</H3>'
        "<DL><p>"
        '<DT><A HREF="https://example.org/level3" ADD_DATE="1700000035">Level 3</A>'
        "</DL><p>"
        '<DT><A HREF="https://example.org/level2">Level 2</A>'
        "</DL><p>"
        "</DL>"
    )
    assert len(source.roots) == 1
    top = source.roots[0]
    assert isinstance(top, ParsedFolder)
    assert top.name == "Front/End"  # a slash is an ordinary character, not a split
    assert top.added_at == "2023-11-14T22:13:53Z"
    middle = top.children[0]
    assert isinstance(middle, ParsedFolder)
    assert middle.name == "Router/Deep"
    assert middle.added_at == "2023-11-14T22:13:54Z"
    assert [(child.url, child.title, child.added_at) for child in middle.children] == [
        ("https://example.org/level3", "Level 3", "2023-11-14T22:13:55Z")
    ]
    assert (top.children[1].url, top.children[1].title) == (
        "https://example.org/level2",
        "Level 2",
    )

    # Three sibling levels, one item at the bottom: it must sit in the deepest folder.
    source = parse_bookmark_html(
        '<DL><p><DT><H3>A</H3><DL><p><DT><H3>B</H3><DL><p>'
        '<DT><A HREF="https://example.org/c">c</A>'
        "</DL><p></DL><p></DL><p>"
    )
    assert flatten(source.roots) == [("A / B", "c", "https://example.org/c", None)]


def test_root_level_bookmarks_are_kept_at_the_root(fixture_bytes) -> None:
    source = parse_bookmark_html(fixture_bytes("gbk_export.html"))
    assert folder_names(source.roots) == ["常用网站"]
    assert (source.roots[-1].url, source.roots[-1].title, source.roots[-1].added_at) == (
        "https://example.net/gbk",
        "根层书签",
        "2023-11-14T22:13:43Z",
    )
    assert source.roots[-1].original_url == "https://example.net/gbk"


def test_empty_titles_are_kept() -> None:
    source = parse_bookmark_html(
        '<DL><p><DT><A HREF="https://example.org/a" ADD_DATE="1700000001"></A>'
        '<DT><A HREF="https://example.org/b">   </A>'
        "<DT><A HREF=https://example.org/c ADD_DATE=1700000002>   </A></DL>"
    )
    # The stored original keeps the input's whitespace; only display folds it.
    assert [node.title for node in source.roots] == ["", "   ", "   "]
    assert source.skipped == {}


def test_titles_keep_their_original_whitespace_and_entities() -> None:
    source = parse_bookmark_html(
        '<DL><p><DT><A HREF="https://example.org/a">  a  b   c  </A>'
        '<DT><A HREF="https://example.org/b">x &amp; y &quot;z&quot;</A>'
        "<DT><H3> F  o  l  d  e  r </H3><DL><p></DL>"
    )
    item_a, item_b, folder = source.roots
    assert item_a.title == "  a  b   c  "  # consecutive and leading/trailing spaces stay
    assert item_b.title == 'x & y "z"'  # entities are decoded, nothing else
    assert folder.name == " F  o  l  d  e  r "
    assert fold_whitespace(item_a.title) == "a b c"  # display form is separate
    assert fold_whitespace(folder.name) == "F o l d e r"


def test_personal_toolbar_marker_is_the_only_root_role() -> None:
    source = parse_bookmark_html(
        "<DL><p>"
        '<DT><H3 PERSONAL_TOOLBAR_FOLDER="true">书签栏</H3><DL><p></DL>'
        "<DT><H3>普通目录</H3><DL><p></DL>"
        "<DT><H3>Bookmarks bar</H3><DL><p></DL>"
        "</DL>"
    )
    toolbar, ordinary, lookalike = source.roots
    assert toolbar.root_kind == "bookmark_bar"
    assert ordinary.root_kind is None
    # A familiar title without the marker is not a browser root.
    assert lookalike.root_kind is None


def test_a_repeated_toolbar_marker_does_not_claim_a_second_root() -> None:
    source = parse_bookmark_html(
        "<DL><p>"
        '<DT><H3 PERSONAL_TOOLBAR_FOLDER="true">书签栏</H3><DL><p></DL>'
        '<DT><H3 PERSONAL_TOOLBAR_FOLDER="true">重复标记</H3><DL><p></DL>'
        "</DL>"
    )
    first, repeated = source.roots
    assert first.root_kind == "bookmark_bar"
    # Only one folder can be the toolbar root; a second marker stays an ordinary folder.
    assert repeated.root_kind is None
    assert repeated.name == "重复标记"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"1700000000"', "2023-11-14T22:13:20Z"),
        ('"1700000046"', "2023-11-14T22:14:06Z"),
        ('"0"', None),
        ('"-5"', None),
        ('"not-a-number"', None),
        ('"99999999999999999999"', None),
        ("", None),
    ],
)
def test_add_date_is_unix_seconds_in_utc(raw: str, expected: str | None) -> None:
    attribute = f" ADD_DATE={raw}" if raw else ""
    source = parse_bookmark_html(f'<DL><p><DT><A HREF="https://example.org/x"{attribute}>t</A>')
    assert source.roots[0].added_at == expected
    source = parse_bookmark_html(f"<DL><p><DT><H3{attribute}>f</H3></DL>")
    assert source.roots[0].added_at == expected


def test_gbk_bytes_are_decoded(fixture_bytes) -> None:
    data = fixture_bytes("gbk_export.html")
    with pytest.raises(UnicodeDecodeError):
        data.decode("utf-8")  # the fixture really is not UTF-8
    assert decode_bookmark_html(data).startswith("<!DOCTYPE NETSCAPE-Bookmark-file-1>")
    assert flatten(parse_bookmark_html(data).roots) == [
        ("常用网站", "示例站点（中文标题）", "https://example.com/zh", "2023-11-14T22:13:41Z"),
        (
            "常用网站",
            "中文地址参数",
            "https://example.org/search?kw=%E4%B8%AD%E6%96%87",
            "2023-11-14T22:13:42Z",
        ),
        ("", "根层书签", "https://example.net/gbk", "2023-11-14T22:13:43Z"),
    ]


def test_entities_are_unescaped() -> None:
    source = parse_bookmark_html(
        '<DL><p><DT><H3>Research &lt;draft&gt; &amp; notes</H3>'
        "<DL><p>"
        '<DT><A HREF="https://example.org/search?q=a&amp;b=c" ADD_DATE="1700000000">'
        "Search &quot;a&quot; &lt;b&gt; &#39;c&#39; &copy;</A>"
        "</DL><p></DL>"
    )
    assert source.roots[0].name == "Research <draft> & notes"
    assert (source.roots[0].children[0].url, source.roots[0].children[0].title) == (
        "https://example.org/search?q=a&b=c",
        'Search "a" <b> \'c' + "' ©",
    )
    assert source.roots[0].children[0].added_at == "2023-11-14T22:13:20Z"
    assert source.roots[0].children[0].original_url == "https://example.org/search?q=a&b=c"


def test_bookmarklet_with_angle_bracket_is_kept_whole() -> None:
    source = parse_bookmark_html(f'<DL><p><DT><A HREF="{BOOKMARKLET}">Count things</A></DL>')
    assert [(item.url, item.title) for item in source.roots] == [(BOOKMARKLET, "Count things")]
    assert source.skipped == {}


def test_skipped_bookmarks_are_counted_by_reason(fixture_bytes) -> None:
    source = parse_bookmark_html(fixture_bytes("tricky.html"))
    assert source.skipped == {
        "no_href": 1,
        "empty_url": 1,
        "invalid_url": 2,
        "unsupported_scheme": 3,
    }


def test_tricky_fixture_parses_completely(fixture_bytes) -> None:
    source = parse_bookmark_html(fixture_bytes("tricky.html"))
    assert flatten(source.roots) == [
        ("", "Unquoted attributes", "https://example.org/unquoted", "2023-11-14T22:13:50Z"),
        ("", "Single & quoted", "https://example.org/single", "2023-11-14T22:13:51Z"),
        ("", 'Search "a" <b> \'c\'', "https://example.org/search?q=a&b=c", "2023-11-14T22:13:52Z"),
        (
            "前端/框架 / Vue/Router",
            "Nested three levels",
            "https://example.org/vue/router",
            "2023-11-14T22:13:55Z",
        ),
        ("前端/框架", "Vue", "https://example.org/vue", "2023-11-14T22:13:56Z"),
        ("Empty titles", "", "https://example.org/empty-title", "2023-11-14T22:13:58Z"),
        ("Empty titles", "   ", "https://example.org/blank-title", "2023-11-14T22:13:59Z"),
        ("", "Count things", BOOKMARKLET, None),
        ("", "Zero date", "https://example.org/zero-date", None),
        ("", "Bad date", "https://example.org/bad-date", None),
        ("", "FTP is accepted", "ftp://files.example.org/pub/", "2023-11-14T22:14:03Z"),
        ("", "  Padded  ", "https://example.org/padded#frag", "2023-11-14T22:14:04Z"),
        ("", "Outside any DL", "https://example.org/outside", None),
        (
            "Second block",
            "From the second top-level list",
            "https://example.org/second-block",
            "2023-11-14T22:14:06Z",
        ),
    ]
    assert folder_names(source.roots) == ["前端/框架", "Empty titles", "Second block"]


def test_chrome_export(fixture_bytes) -> None:
    source = parse_bookmark_html(fixture_bytes("chrome_export.html"))
    assert flatten(source.roots) == [
        ("书签栏", "Example Domain", "https://example.com/", "2023-11-14T22:13:21Z"),
        (
            "书签栏 / 开发 & 工具",
            'Search "a & b"',
            "https://example.org/search?q=a&b=c",
            "2023-11-14T22:13:23Z",
        ),
        (
            "书签栏 / 开发 & 工具",
            "Example 文档",
            "https://example.org/docs",
            "2023-11-14T22:13:24Z",
        ),
        ("其他书签", "Example Page", "https://example.net/page", "2023-11-14T22:13:26Z"),
    ]
    assert source.skipped == {}


def test_firefox_export(fixture_bytes) -> None:
    source = parse_bookmark_html(fixture_bytes("firefox_export.html"))
    assert flatten(source.roots) == [
        (
            "Bookmarks Toolbar",
            "Example Domain\n        with a wrapped title",
            "https://example.com/",
            "2023-11-14T22:13:31Z",
        ),
        (
            "Bookmarks Toolbar / News",
            "Example News",
            "https://news.example.org/feed",
            "2023-11-14T22:13:33Z",
        ),
        (
            "Bookmarks Toolbar / News",
            "Example Blog",
            "https://blog.example.org/posts/1",
            "2023-11-14T22:13:34Z",
        ),
        (
            "Research <draft>",
            "Paper 7",
            "https://research.example.net/paper?id=7",
            "2023-11-14T22:13:36Z",
        ),
    ]
    assert source.skipped == {}


def test_inline_markup_inside_a_title_keeps_its_text() -> None:
    # A non-structural inline tag inside a title is flattened, not dropped:
    # <A HREF="https://example.com/">a<b>c</A> keeps every character.
    source = parse_bookmark_html(
        '<DL><p><DT><A HREF="https://example.com/a" ADD_DATE="1700000000">a<b>c</A>'
        '<DT><A HREF="https://example.com/b">a<b><i>x</i>y</b>c</A>'
        "</DL>"
    )
    assert [(item.url, item.title) for item in source.roots] == [
        ("https://example.com/a", "abc"),
        ("https://example.com/b", "abixyc"),
    ]
    assert source.skipped == {}


def test_structural_tags_inside_a_title_still_end_it() -> None:
    # dt/dl/dd/hr/h3/a (and </a>) are Netscape structure, not inline decoration:
    # they keep ending the current title exactly as before the flattening fix.
    source = parse_bookmark_html(
        '<DL><p><DT><A HREF="https://example.com/dt">a<dt>b</A>'
        '<DT><A HREF="https://example.com/hr">a<hr>b</A>'
        '<DT><A HREF="https://example.com/h3">a<h3>b</A>'
        "<DL><p>"
        '<DT><A HREF="https://example.com/close">kept</A>'
        "</DL><p></DL>"
    )
    assert flatten(source.roots) == [
        ("", "a", "https://example.com/dt", None),
        ("", "a", "https://example.com/hr", None),
        ("", "a", "https://example.com/h3", None),
        ("b", "kept", "https://example.com/close", None),
    ]
    assert source.skipped == {}


def test_bare_less_than_stays_literal_next_to_inline_markup() -> None:
    source = parse_bookmark_html(
        '<DL><p><DT><A HREF="https://example.com/lt">a < b</A>'
        '<DT><A HREF="https://example.com/lt2">a << b<b>c</A>'
        "</DL>"
    )
    assert [(item.url, item.title) for item in source.roots] == [
        ("https://example.com/lt", "a < b"),
        ("https://example.com/lt2", "a << bbc"),
    ]
    assert source.skipped == {}


def test_markup_browsers_really_write_is_handled() -> None:
    # Header, comment and meta line as in every export; icon values are long base64
    # strings that end in "=" right before the closing quote; titles may wrap lines.
    document = "\n".join(
        [
            "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
            "<!-- This is an automatically generated file.",
            "     It will be read and overwritten. DO NOT EDIT! -->",
            '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
            "<TITLE>Bookmarks ==</TITLE>",
            "<H1>Bookmarks</H1>",
            "<DL><p>",
            '    <DT><H3 ADD_DATE="1700000000" LAST_MODIFIED="1700000001" ',
            'PERSONAL_TOOLBAR_FOLDER="true">书签栏 == &quot;q&quot;</H3>',
            "    <DL><p>",
            '        <DT><A HREF="https://example.com/" ADD_DATE="1700000002" ',
            'ICON="data:image/png;base64,iVBORw0KGgoAAAANSUhEUg==">Example ==</A>',
            '        <DT><A HREF="https://example.org/x?a=1&amp;b=2" ADD_DATE="1700000003" ',
            'ICON_URI="http://example.org/favicon.ico" ',
            'ICON="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAA==">Line one',
            "            line two</A>",
            "        <DD>Added by hand, with a &gt; sign and <b>markup</b>",
            "    </DL><p>",
            "</DL><p>",
        ]
    )
    source = parse_bookmark_html(document)
    assert flatten(source.roots) == [
        ("书签栏 == \"q\"", "Example ==", "https://example.com/", "2023-11-14T22:13:22Z"),
        (
            "书签栏 == \"q\"",
            "Line one\n            line two",
            "https://example.org/x?a=1&b=2",
            "2023-11-14T22:13:23Z",
        ),
    ]
    assert source.skipped == {}


def test_byte_input_honours_bom_then_utf8_then_gb18030() -> None:
    body = '<DL><p><DT><A HREF="https://example.com/" ADD_DATE="1700000000">标题</A></DL>'
    expected = [
        (item.url, item.title, item.added_at)
        for item in (
            ParsedItem(url="https://example.com/", title="标题", added_at="2023-11-14T22:13:20Z"),
        )
    ]
    variants = (
        body.encode("utf-8"),
        b"\xef\xbb\xbf" + body.encode("utf-8"),
        body.encode("gbk"),
        body.encode("utf-16"),
    )
    for data in variants:
        assert decode_bookmark_html(data) == body
        assert [(i.url, i.title, i.added_at) for i in parse_bookmark_html(data).roots] == expected
    assert [(i.url, i.title, i.added_at) for i in parse_bookmark_html(body).roots] == expected


def test_undecodable_bytes_fall_back_to_replacement_characters() -> None:
    data = b'<DL><p><DT><A HREF="https://example.com/">caf\xe9</A></DL>'
    source = parse_bookmark_html(data)
    assert [(item.url, item.title) for item in source.roots] == [("https://example.com/", "caf�")]


def test_malformed_markup_does_not_lose_structure() -> None:
    # A bare "<" in a title, a missing </A>, unbalanced </DL>s and a comment holding tags.
    source = parse_bookmark_html(
        '<!-- <DT><A HREF="https://example.org/in-comment">no</A> -->'
        '<DL><p><DT><H3>F</H3><DL><p>'
        '<DT><A HREF="https://example.org/lt">a < b</A>'
        '<DT><A HREF="https://example.org/unclosed">Unclosed'
        '<DT><A HREF="https://example.org/after">After</A>'
        "</DL><p></DL><p></DL><p></DL><p>"
        '<DT><A HREF="https://example.org/tail">Tail</A>'
    )
    assert flatten(source.roots) == [
        ("F", "a < b", "https://example.org/lt", None),
        ("F", "Unclosed", "https://example.org/unclosed", None),
        ("F", "After", "https://example.org/after", None),
        ("", "Tail", "https://example.org/tail", None),
    ]


def test_folder_description_does_not_detach_its_list() -> None:
    source = parse_bookmark_html(
        '<DL><p><DT><H3>F</H3><DD>folder description\n<DL><p>'
        '<DT><A HREF="https://example.org/in-f">in f</A></DL><p>'
        "</DL><p>"
    )
    assert flatten(source.roots) == [("F", "in f", "https://example.org/in-f", None)]


@pytest.mark.parametrize("text", ["", "not html at all", "<html><body><h1>Page</h1></body></html>"])
def test_documents_without_bookmarks_parse_to_nothing(text: str) -> None:
    source = parse_bookmark_html(text)
    assert source.roots == []
    assert source.skipped == {}
