"""Shared shapes for the library: parsed bookmarks, pages, and small query helpers."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

ISO_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
MAX_PAGE_SIZE = 500
# SQLite allows a few hundred bound parameters at the very least; stay well below.
PARAM_CHUNK_SIZE = 500
# Character that quotes LIKE wildcards inside a pattern (used with ``ESCAPE '\'``).
LIKE_ESCAPE = "\\"
_WS_RE = re.compile(r"\s+")


def fold_whitespace(text: str) -> str:
    """``text`` with every run of whitespace folded to one space and trimmed.

    Display-only: stored titles keep the input's own whitespace so a re-import or
    export never rewrites the original value.
    """
    return _WS_RE.sub(" ", text).strip()


def epoch_to_iso(seconds: int) -> str | None:
    """Unix seconds as UTC ``YYYY-MM-DDTHH:MM:SSZ``; zero, negative or out of range gives None."""
    if seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, tz=UTC).strftime(ISO_TIME_FORMAT)
    except (OverflowError, OSError, ValueError):
        return None


def count_skip(skipped: dict[str, int], reason: str) -> None:
    """Add one to the ``reason -> count`` table of an import report."""
    skipped[reason] = skipped.get(reason, 0) + 1


@dataclass
class ParsedItem:
    url: str
    title: str
    added_at: str | None = None
    original_url: str | None = None
    external_id: str | None = None
    external_guid: str | None = None
    # Set when the item comes from a stored mirror; None when it comes from parsing an input.
    resource_id: int | None = None


@dataclass
class ParsedFolder:
    name: str
    children: list["ParsedNode"] = field(default_factory=list)
    external_id: str = ""
    added_at: str | None = None
    root_kind: str | None = None
    external_guid: str | None = None


type ParsedNode = ParsedFolder | ParsedItem


@dataclass
class ParsedSource:
    roots: list[ParsedNode] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    # True when the document is a recognized Netscape bookmark export (DOCTYPE
    # present); only such a document may produce an empty parsed source that
    # the writer treats as a legitimate empty snapshot.
    is_netscape_export: bool = False


@dataclass
class Page[T]:
    """One page of a list: ``items`` plus what is needed to ask for the next one."""

    items: list[T]
    total: int
    limit: int
    offset: int


def iso_to_epoch(iso: str | None) -> int | None:
    """Inverse of ``epoch_to_iso``: UTC ``YYYY-MM-DDTHH:MM:SSZ`` as Unix seconds.

    None, an empty string or anything not in that format gives None.
    """
    if not iso:
        return None
    try:
        moment = datetime.strptime(iso, ISO_TIME_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None
    return int(moment.timestamp())


def clamp_page(limit: int, offset: int) -> tuple[int, int]:
    """Keep ``limit`` within 1..MAX_PAGE_SIZE and ``offset`` at 0 or more."""
    return max(1, min(MAX_PAGE_SIZE, limit)), max(0, offset)


def split_terms(q: str | None) -> list[str]:
    """Query text split on whitespace; repeated words (ignoring case) appear once."""
    seen: dict[str, None] = {}
    for term in (q or "").split():
        seen.setdefault(term.casefold(), None)
    return list(seen)


def like_contains(term: str) -> str:
    """``term`` as a LIKE pattern matching it as a substring, wildcards included.

    Meant for ``column LIKE ? ESCAPE '\'``.
    """
    escaped = (
        term.replace(LIKE_ESCAPE, LIKE_ESCAPE * 2)
        .replace("%", LIKE_ESCAPE + "%")
        .replace("_", LIKE_ESCAPE + "_")
    )
    return f"%{escaped}%"


def chunked[T](values: Iterable[T], size: int = PARAM_CHUNK_SIZE) -> Iterator[list[T]]:
    """The values in consecutive lists of at most ``size`` items."""
    batch: list[T] = []
    for value in values:
        batch.append(value)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch
