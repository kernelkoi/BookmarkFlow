"""HTML bookmark exporter (D2: real Netscape format with folder hierarchy)."""

from typing import Any


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def export_html(bookmarks: list[dict[str, Any]], folders: list[dict[str, Any]] = None) -> str:
    """Render bookmarks as a Netscape-format HTML file.

    Rebuilds the nested DL structure from absolute folder paths; bookmarks
    without a folder live directly under the root.
    """
    folders = folders or []
    name_of = {f["path"]: f["name"] for f in folders if f.get("path")}
    children: dict[str, list[str]] = {}
    for f in folders:
        p = f.get("path") or ""
        if not p:
            continue
        parent = "/".join(p.split("/")[:-1])
        children.setdefault(parent, []).append(p)

    book_by_folder: dict[str, list[dict]] = {}
    orphans: list[dict] = []
    for b in bookmarks:
        p = b.get("folder_path") or ""
        if p:
            book_by_folder.setdefault(p, []).append(b)
        else:
            orphans.append(b)

    lines = [
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>",
        '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
        "<TITLE>Bookmarks</TITLE>",
        "<H1>Bookmarks</H1>",
    ]

    def render(path: str, depth: int) -> str:
        pad = "    " * depth
        out = [f"{pad}<DL><p>"]
        for child in children.get(path, []):
            name = _escape(name_of.get(child, child.rsplit("/", 1)[-1]))
            out.append(f'{pad}    <DT><H3>{name}</H3>')
            out.append(render(child, depth + 1))
        for b in book_by_folder.get(path, []):
            url = _escape(b["url"])
            title = _escape(b.get("title") or url)
            out.append(f'{pad}    <DT><A HREF="{url}">{title}</A>')
        out.append(f"{pad}</DL><p>")
        return "\n".join(out)

    lines.append(render("", 0))
    return "\n".join(lines) + "\n"