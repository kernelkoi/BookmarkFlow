"""Netscape-format bookmark HTML: a tag-stream parser that keeps folder nesting.

Bookmark files are not ordinary HTML documents: browsers write a flat run of tags
(``<DL><p>`` with sibling ``<DT>`` entries), so tree-building parsers mangle the
nesting. Tags are scanned in document order instead: a ``<DL>`` opens the body of
the folder announced by the preceding ``<H3>`` and the matching ``</DL>`` closes it.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from html import unescape

from app.services.library.types import (
    ParsedFolder,
    ParsedItem,
    ParsedNode,
    ParsedSource,
    count_skip,
    epoch_to_iso,
)
from app.services.library.urls import normalize_or_skip

NO_HREF = "no_href"

_BOMS: tuple[tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe\x00\x00", "utf-32"),
    (b"\x00\x00\xfe\xff", "utf-32"),
    (b"\xff\xfe", "utf-16"),
    (b"\xfe\xff", "utf-16"),
)
# Tried in order when there is no BOM; GB18030 covers the legacy Chinese exports.
_FALLBACK_ENCODINGS = ("utf-8-sig", "gb18030")

_OPEN_QUOTE_RE = re.compile(r"""=\s*(["'])""")
_TAG_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
_ATTR_RE = re.compile(r"""([^\s=/>"']+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]*))""")
# Recognizes the doctype every Netscape bookmark export writes; used to tell an
# empty export apart from a file that simply has no bookmarks.
_NETSCAPE_DOCTYPE_RE = re.compile(r"<!doctype\s+netscape-bookmark-file-1\s*>", re.IGNORECASE)
# Structural tags; any of them ends an <A>/<H3> whose close tag is missing.
_STRUCTURAL_TAGS = frozenset({"dt", "dl", "/dl", "dd", "hr", "h3", "a"})
# <A> and <H3> carry a title in their text.
_TITLE_TAGS = frozenset({"h3", "a"})


def decode_bookmark_html(data: bytes) -> str:
    """Decode export bytes: by BOM when present, else UTF-8, else GB18030."""
    for bom, encoding in _BOMS:
        if data.startswith(bom):
            return data.decode(encoding, errors="replace").lstrip("\ufeff")
    for encoding in _FALLBACK_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_bookmark_html(data: str | bytes) -> ParsedSource:
    """Parse a bookmark export into root nodes plus a ``reason -> count`` skip table."""
    text = decode_bookmark_html(data) if isinstance(data, bytes) else data
    is_netscape = _NETSCAPE_DOCTYPE_RE.search(text) is not None
    parser = _Parser(has_netscape_doctype=is_netscape)
    for is_tag, token in _iter_tokens(text):
        parser.feed(is_tag, token)
    parser.close()
    return parser.result()


def _iter_tokens(text: str) -> Iterator[tuple[bool, str]]:
    """Yield ``(is_tag, token)`` in document order; comments are dropped.

    A bare ``<`` that does not start a tag (as in a title like ``a < b``) is text.
    """
    pos = 0
    length = len(text)
    while pos < length:
        lt = text.find("<", pos)
        if lt < 0:
            yield False, text[pos:]
            return
        if lt > pos:
            yield False, text[pos:lt]
        following = text[lt + 1 : lt + 2]
        if following == "!" and text.startswith("<!--", lt):
            end = text.find("-->", lt + 4)
            pos = length if end < 0 else end + 3
        elif following in ("/", "!", "?") or (following.isascii() and following.isalpha()):
            pos = _tag_end(text, lt)
            yield True, text[lt:pos]
        else:
            yield False, "<"
            pos = lt + 1


def _tag_end(text: str, start: int) -> int:
    """Index just past the tag that starts at ``text[start] == "<"``.

    A ``>`` inside a quoted attribute value (a bookmarklet's ``a>b``) does not
    close the tag. Only a quote right after ``=`` opens a value, so apostrophes
    in bare values stay harmless.
    """
    pos = start
    while (gt := text.find(">", pos)) >= 0:
        opener = _unclosed_quote(text, start, gt)
        if opener is None:
            return gt + 1
        close = text.find(opener.group(1), opener.end())
        if close < 0:
            return gt + 1
        pos = close + 1
    return len(text)


def _unclosed_quote(text: str, start: int, limit: int) -> re.Match[str] | None:
    """The opening quote between ``start`` and ``limit`` not closed before ``limit``."""
    cursor = start
    while (opener := _OPEN_QUOTE_RE.search(text, cursor, limit)) is not None:
        close = text.find(opener.group(1), opener.end(), limit)
        if close < 0:
            return opener
        cursor = close + 1
    return None


def _split_tag(raw: str) -> tuple[str, str]:
    """Return ``(name, attribute source)``; ``name`` is ``/x`` for an end tag, "" for noise."""
    body = raw[1:-1]
    closing = body.startswith("/")
    match = _TAG_NAME_RE.match(body, 1 if closing else 0)
    if match is None:
        return "", ""
    return ("/" if closing else "") + match.group().lower(), body[match.end() :]


def _parse_attrs(source: str) -> dict[str, str]:
    """Attribute values in any quoting style, keyed by lower-case name and unescaped."""
    attrs: dict[str, str] = {}
    for match in _ATTR_RE.finditer(source):
        value = next((group for group in match.groups()[1:] if group is not None), "")
        attrs[match.group(1).lower()] = unescape(value)
    return attrs


def _added_at(value: str | None) -> str | None:
    """``ADD_DATE`` holds Unix seconds; missing, zero or garbage gives None."""
    if not value:
        return None
    try:
        return epoch_to_iso(int(value.strip()))
    except ValueError:
        return None


def _title_text(parts: list[str]) -> str:
    """Element text as written: entity-decoded, whitespace untouched.

    The stored original keeps the input's own runs of spaces and its leading and
    trailing whitespace; normalization is a display concern only, so re-importing
    or exporting can never rewrite the original value.
    """
    return unescape("".join(parts))


@dataclass
class _Capture:
    """An open ``<A>`` or ``<H3>`` element while its title text is being collected."""

    name: str
    attrs: dict[str, str]
    parts: list[str] = field(default_factory=list)


class _Parser:
    def __init__(self, has_netscape_doctype: bool = False) -> None:
        self.roots: list[ParsedNode] = []
        # One frame per open <DL>; None is the file's top-level list.
        self.stack: list[ParsedFolder | None] = []
        # The folder announced by the last <H3>, waiting for the <DL> that holds its body.
        self.pending: ParsedFolder | None = None
        self.skipped: dict[str, int] = {}
        self.capture: _Capture | None = None
        self.has_netscape_doctype = has_netscape_doctype
        # Only the first PERSONAL_TOOLBAR_FOLDER marker names the toolbar root;
        # a repeated marker is an ordinary folder, not a second root role.
        self.marker_used = False

    def feed(self, is_tag: bool, token: str) -> None:
        if not is_tag:
            if self.capture is not None:
                self.capture.parts.append(token)
            return
        name, attrs = _split_tag(token)
        if self.capture is not None:
            if name == "/" + self.capture.name:
                self._finish_capture()
                return
            if name not in _STRUCTURAL_TAGS:
                # Inline markup (bold/italic …) inside a title is flattened:
                # its tag text joins the title instead of ending the capture.
                if not name.startswith("/"):
                    self.capture.parts.append(name)
                return
            self._finish_capture()
        if name in _TITLE_TAGS or name == "dt":
            # A new entry starts, so a folder still waiting for its <DL> stays empty.
            self.pending = None
            if name in _TITLE_TAGS:
                self.capture = _Capture(name=name, attrs=_parse_attrs(attrs))
        elif name == "dl":
            self.stack.append(self.pending)
            self.pending = None
        elif name == "/dl":
            if self.stack:
                self.stack.pop()
            self.pending = None

    def close(self) -> None:
        self._finish_capture()

    def result(self) -> ParsedSource:
        parsed = ParsedSource(roots=self.roots, skipped=self.skipped)
        parsed.is_netscape_export = self.has_netscape_doctype
        return parsed

    def _container(self) -> list[ParsedNode]:
        for frame in reversed(self.stack):
            if frame is not None:
                return frame.children
        return self.roots

    def _finish_capture(self) -> None:
        capture = self.capture
        if capture is None:
            return
        self.capture = None
        text = _title_text(capture.parts)
        added_at = _added_at(capture.attrs.get("add_date"))
        if capture.name == "h3":
            marker = capture.attrs.get("personal_toolbar_folder", "").lower() == "true"
            root_kind = None
            if marker and not self.marker_used:
                self.marker_used = True
                root_kind = "bookmark_bar"
            folder = ParsedFolder(
                name=text,
                added_at=added_at,
                # Only the explicit marker is a recognized root role; a folder
                # that merely has a familiar name is an ordinary folder.
                root_kind=root_kind,
            )
            self._container().append(folder)
            self.pending = folder
            return
        href = capture.attrs.get("href")
        if href is None:
            count_skip(self.skipped, NO_HREF)
            return
        # ``href`` is the entity-decoded attribute value as written in the file;
        # ``url`` is that value stripped of surrounding whitespace. The original
        # form is preserved on the item, normalization happens later in the writer.
        url = href.strip()
        if normalize_or_skip(url, self.skipped) is not None:
            self._container().append(
                ParsedItem(url=url, title=text, added_at=added_at, original_url=href)
            )
