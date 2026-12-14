"""Netscape bookmark HTML, the format every browser can import.

``export_html`` writes parsed nodes back out so that ``parse_bookmark_html``
reads the same nodes again: folder names and titles become element text with
``&``, ``<`` and ``>`` escaped, addresses go into double-quoted attributes with
the quotes escaped as well. Text is written as it is given; the parser folds
runs of whitespace in a title and trims it, so titles keep the form it produces.

A folder marked as a source's bookmark bar gets the standard
``PERSONAL_TOOLBAR_FOLDER="true"`` attribute; nothing else is claimed to be a
browser's permanent root, and the parser does not read that attribute back.
"""

from html import escape

from app.services.library.types import ParsedFolder, ParsedNode, iso_to_epoch

DOCTYPE = "<!DOCTYPE NETSCAPE-Bookmark-file-1>"
INDENT = "    "
TOOLBAR_MARKER = ' PERSONAL_TOOLBAR_FOLDER="true"'

# The prologue browsers write ahead of the bookmark list.
_PROLOGUE = (
    DOCTYPE,
    "<!-- This is an automatically generated file.",
    "     It will be read and overwritten.",
    "     DO NOT EDIT! -->",
    '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">',
)


def export_html(nodes: list[ParsedNode], title: str = "BookmarkFlow") -> str:
    """Write ``nodes`` as Netscape bookmark HTML (UTF-8 text, one entry per line).

    ``title`` heads the document. Every bookmark carries ``added_at`` as
    ``ADD_DATE`` (Unix seconds) when it has one; a folder does the same.
    """
    shown = escape(title, quote=False)
    lines = [*_PROLOGUE, f"<TITLE>{shown}</TITLE>", f"<H1>{shown}</H1>", "<DL><p>"]
    _write_nodes(nodes, 1, lines)
    lines.append("</DL><p>")
    return "\n".join(lines) + "\n"


def _write_nodes(nodes: list[ParsedNode], depth: int, lines: list[str]) -> None:
    """Append ``nodes`` to ``lines``: a bookmark on one line, a folder as a list of its own."""
    pad = INDENT * depth
    for node in nodes:
        added = _added_date(node.added_at)
        if isinstance(node, ParsedFolder):
            lines.append(f"{pad}<DT><H3{added}{_toolbar(node.root_kind)}>{_text(node.name)}</H3>")
            lines.append(f"{pad}<DL><p>")
            _write_nodes(node.children, depth + 1, lines)
            lines.append(f"{pad}</DL><p>")
        else:
            lines.append(f'{pad}<DT><A HREF="{_attr(node.url)}"{added}>{_text(node.title)}</A>')


def _toolbar(root_kind: str | None) -> str:
    """The bar marker only for a source root confirmed to be the bookmark bar."""
    return TOOLBAR_MARKER if root_kind == "bookmark_bar" else ""


def _text(value: str) -> str:
    """Element text; the parser unescapes exactly these three."""
    return escape(value, quote=False)


def _attr(value: str) -> str:
    """A double-quoted attribute value; no quote of either kind is left inside."""
    return escape(value, quote=True)


def _added_date(iso: str | None) -> str:
    """`` ADD_DATE="..."`` with the Unix seconds of ``iso``, or nothing without a time."""
    seconds = iso_to_epoch(iso)
    return "" if seconds is None else f' ADD_DATE="{seconds}"'
