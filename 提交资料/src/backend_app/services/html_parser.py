"""HTML bookmark parser (D2)."""

from urllib.parse import urlparse

from bs4 import BeautifulSoup


def _valid_url(url: str) -> bool:
    """Accept http/https URLs (and other schemes with a host)."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except (ValueError, AttributeError):
        return False
    return bool(parsed.scheme) and bool(parsed.netloc)


def _element_depth(node) -> int:
    """Depth counting ancestor elements (root = 0)."""
    depth = 0
    parent = node.parent
    while parent is not None and getattr(parent, "name", None) is not None:
        depth += 1
        parent = parent.parent
    return depth


def parse_bookmark_html(text: str) -> dict:
    """Parse a Netscape-style bookmark HTML file.

    Netscape files are not well-formed HTML for common parsers, so instead of
    relying on DT/DL nesting we walk every <H3>/<A> in document order and keep
    a folder stack keyed by element depth. An <H3> opens a folder; an <A>
    belongs to the folders currently open at its depth.

    Returns {"folders": [...], "bookmarks": [...], "skipped": int}.
    """
    soup = BeautifulSoup(text, "html.parser")

    folders: list[dict] = []
    bookmarks: list[dict] = []
    skipped = 0
    stack: list[tuple[int, str]] = []  # (depth, folder name)

    for node in soup.find_all(["h3", "a"]):
        depth = _element_depth(node)
        # close folders opened at a depth >= this node's depth
        while stack and stack[-1][0] >= depth:
            stack.pop()
        if node.name == "h3":
            name = node.get_text(strip=True)
            if not name:
                skipped += 1
                continue
            path = "/".join(n for _, n in stack)
            full = f"{path}/{name}" if path else name
            if not any(f["path"] == full for f in folders):
                folders.append({"name": name, "path": full, "origin": "html"})
            stack.append((depth, name))
        else:  # <a>
            href = (node.get("href") or "").strip()
            title = node.get_text(strip=True)
            if not _valid_url(href):
                skipped += 1
                continue
            if not title:
                skipped += 1
                continue
            bookmarks.append({
                "url": href,
                "title": title,
                "folder_path": "/".join(n for _, n in stack),
                "origin": "html",
            })

    return {"folders": folders, "bookmarks": bookmarks, "skipped": skipped}