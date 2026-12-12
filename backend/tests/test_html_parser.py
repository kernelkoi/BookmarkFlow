"""D2 parser test: 3-level nesting, 5 bookmarks, 1 illegal URL."""

from app.services.html_parser import parse_bookmark_html

SAMPLE = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE>
<H1>Bookmarks</H1>
<DL><p>
    <DT><A HREF="javascript:void(0)">非法书签</A>
    <DT><H3>书签栏</H3>
    <DL><p>
        <DT><A HREF="https://github.com">GitHub</A>
        <DT><H3>开发</H3>
        <DL><p>
            <DT><A HREF="https://example.com/page1">Example 1</A>
            <DT><H3>前端</H3>
            <DL><p>
                <DT><A HREF="https://react.dev">React</A>
                <DT><A HREF="https://vuejs.org">Vue</A>
            </DL><p>
        </DL><p>
        <DT><A HREF="https://python.org">Python</A>
    </DL><p>
</DL><p>
"""


def main() -> None:
    result = parse_bookmark_html(SAMPLE)
    print("folders:", result["folders"])
    print("bookmarks:", result["bookmarks"])
    print("skipped:", result["skipped"])

    assert result["skipped"] == 1, "1 illegal/empty bookmark skipped"
    assert len(result["bookmarks"]) == 5, "5 valid bookmarks"
    assert len(result["folders"]) == 3, "3 folders"

    by_path = {f["path"]: f for f in result["folders"]}
    assert set(by_path) == {"书签栏", "书签栏/开发", "书签栏/开发/前端"}
    assert by_path["书签栏"]["name"] == "书签栏"

    url_map = {b["url"]: b for b in result["bookmarks"]}
    assert url_map["https://react.dev"]["title"] == "React"
    assert url_map["https://github.com"]["title"] == "GitHub"
    assert url_map["https://example.com/page1"]["folder_path"] == "书签栏/开发"
    assert url_map["https://python.org"]["folder_path"] == "书签栏"
    # illegal URL not present
    assert "javascript:void(0)" not in url_map
    # browser-tool artifact folder must not leak
    for f in result["folders"]:
        assert f["origin"] == "html"
    assert all(b["origin"] == "html" for b in result["bookmarks"])
    print("PASS")


if __name__ == "__main__":
    main()