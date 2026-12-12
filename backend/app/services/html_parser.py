"""HTML bookmark parser (D2)."""

import re
from html import unescape
from urllib.parse import urlparse

# Netscape bookmark files are tag-stream files, not nested trees: browsers
# write <DL><p> with sibling <DT>s, so DOM parsers (html.parser / lxml)
# mangle the nesting. We scan tags in document order instead: each <DL>
# opens the body of the folder announced by the preceding <H3>, and each
# </DL> closes it.
_TAG_RE = re.compile(
    r"(?P<dl_open><dl\b[^>]*>)"
    r"|(?P<dl_close></dl\s*>)"
    r"|(?P<h3><h3\b[^>]*>(?P<h3_text>.*?)</h3\s*>)"
    r"|(?P<a><a\s[^>]*?href=(?P<a_quote>[\"'])(?P<a_href>.*?)(?P=a_quote)"
    r"[^>]*>(?P<a_text>.*?)</a\s*>)",
    re.IGNORECASE | re.DOTALL,
)


def _valid_url(url: str) -> bool:
    """Accept http/https URLs (and other schemes with a host)."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except (ValueError, AttributeError):
        return False
    return bool(parsed.scheme) and bool(parsed.netloc)


def parse_bookmark_html(text: str) -> dict:
    """Parse a Netscape-style bookmark HTML file.

    Returns {"folders": [...], "bookmarks": [...], "skipped": int}.
    """
    folders: list[dict] = []
    bookmarks: list[dict] = []
    skipped = 0
    stack: list[str] = []  # currently open folder names (path = "/".join(stack))
    pending_folder: str | None = None  # H3 seen, body starts at next <DL>

    def register_folder(name: str, path: str) -> None:
        if not any(f["path"] == path for f in folders):
            folders.append({"name": name, "path": path, "origin": "html"})

    for m in _TAG_RE.finditer(text):
        if m.group("dl_open"):
            if pending_folder is not None:
                stack.append(pending_folder)
                pending_folder = None
        elif m.group("dl_close"):
            if stack:
                stack.pop()
        elif m.group("h3") is not None:
            name = unescape(m.group("h3_text")).strip()
            if not name:
                skipped += 1
                continue
            full = "/".join(stack + [name]) if stack else name
            register_folder(name, full)
            pending_folder = name
        else:  # <a>
            href = unescape(m.group("a_href")).strip()
            title = unescape(m.group("a_text")).strip()
            if not _valid_url(href) or not title:
                skipped += 1
                continue
            bookmarks.append({
                "url": href,
                "title": title,
                "folder_path": "/".join(stack),
                "origin": "html",
            })

    return {"folders": folders, "bookmarks": bookmarks, "skipped": skipped}