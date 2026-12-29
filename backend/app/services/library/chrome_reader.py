"""Read Chromium-based browser bookmarks (Chrome, Edge, Brave, Chromium); never writes.

Each profile keeps a ``Bookmarks`` JSON file under the browser's ``User Data``
directory; the ``Local State`` file next to it maps profile directories to the
names shown in the browser.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.db import Database
from app.errors import ApiError, conflict, invalid, not_found
from app.services.library.types import (
    ParsedFolder,
    ParsedItem,
    ParsedNode,
    ParsedSource,
    count_skip,
    epoch_to_iso,
)
from app.services.library.urls import normalize_or_skip

BROWSERS: dict[str, tuple[str, str]] = {
    "chrome": ("Chrome", "Google/Chrome/User Data"),
    "edge": ("Edge", "Microsoft/Edge/User Data"),
    "brave": ("Brave", "BraveSoftware/Brave-Browser/User Data"),
    "chromium": ("Chromium", "Chromium/User Data"),
}

BOOKMARKS_FILENAME = "Bookmarks"
LOCAL_STATE_FILENAME = "Local State"
UNKNOWN_TYPE = "unknown_type"
ENCODING_SKIP_REASON = "encoding_failed"
ENCODING_FAILURE_TEXT = "编码无法识别：文件既非 UTF-8 也非 GB18030"


class EncodingNotDecodable(Exception):
    """A bookmarks file that is neither UTF-8 nor GB18030; reported, never guessed."""

# WebKit timestamps count microseconds since 1601-01-01, 11 644 473 600 s before Unix.
_WEBKIT_EPOCH_US = 11644473600000000
_ROOT_KEYS: tuple[str, ...] = ("bookmark_bar", "other", "synced")
_FORBIDDEN_IN_PROFILE = ("/", "\\", ":", "\0")
_INCOMPLETE_MESSAGE = "书签文件不完整（不是有效的 JSON），可能正在被浏览器写入，请稍后重试"


@dataclass(frozen=True)
class BrowserTarget:
    kind: str
    profile: str


@dataclass(frozen=True)
class BrowserProfile:
    kind: str
    label: str
    user_data_dir: str
    profile: str
    profile_name: str
    bookmark_count: int
    skip_reason: str | None = None


def webkit_time_to_iso(value: object) -> str | None:
    """WebKit time (microseconds since 1601-01-01) as ISO-8601 UTC; zero or invalid gives None."""
    try:
        micros = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if micros <= 0:
        return None
    return epoch_to_iso((micros - _WEBKIT_EPOCH_US) // 1_000_000)


def read_bookmarks_json(text: str) -> ParsedSource:
    """Convert a ``Bookmarks`` file in bar, other, synced order, retaining empty roots."""
    try:
        document = json.loads(text)
    except ValueError as exc:
        raise conflict("browser_busy", _INCOMPLETE_MESSAGE) from exc
    roots, skipped, _, _, unusable_roots = _convert_shape(document)
    if unusable_roots:
        raise ApiError(400, "invalid_source_structure", "浏览器书签文件的根目录不是有效的目录结构")
    return ParsedSource(roots=roots, skipped=skipped)


def _user_data_dir(db: Database, kind: str) -> tuple[str, Path]:
    """``(browser label, User Data directory)``; unknown kinds give ``unsupported_browser``."""
    if kind not in BROWSERS:
        raise invalid("unsupported_browser", f"不支持的浏览器类型：{kind}")
    label, relative = BROWSERS[kind]
    return label, Path(os.path.abspath(db.settings.browser_base_dir / relative))


def resolve_target(db: Database, target: BrowserTarget) -> tuple[str, str, str]:
    """``(source name, User Data directory, profile display name)``; reads no bookmarks."""
    label, user_data_dir = _user_data_dir(db, target.kind)
    profile_name = _display_name(_read_info_cache(user_data_dir), target.profile)
    return f"{label} · {profile_name}", str(user_data_dir), profile_name


def read_browser_target(db: Database, target: BrowserTarget) -> ParsedSource:
    """Read one profile's bookmarks.

    A missing file gives ``profile_not_found``; one that cannot be read or parsed
    gives ``browser_busy``.
    """
    label, user_data_dir = _user_data_dir(db, target.kind)
    profile = target.profile
    if not profile or profile in (".", "..") or any(ch in profile for ch in _FORBIDDEN_IN_PROFILE):
        raise not_found(f"未找到 {label} 的配置「{profile}」", code="profile_not_found")
    bookmarks_path = user_data_dir / profile / BOOKMARKS_FILENAME
    if not bookmarks_path.is_file():
        raise not_found(
            f"未找到 {label} 配置「{profile}」的书签文件", code="profile_not_found"
        )
    try:
        text, _ = _read_text(bookmarks_path)
    except OSError as exc:
        raise conflict(
            "browser_busy", f"{label} 的书签文件被占用或无法读取，请关闭浏览器后重试"
        ) from exc
    if text is None:
        raise EncodingNotDecodable(ENCODING_SKIP_REASON)
    return read_bookmarks_json(text)


def discover(db: Database) -> list[BrowserProfile]:
    """Profiles that own a readable ``Bookmarks`` file holding at least one url node."""
    profiles: list[BrowserProfile] = []
    for kind in BROWSERS:
        label, user_data_dir = _user_data_dir(db, kind)
        if not user_data_dir.is_dir():
            continue
        info_cache = _read_info_cache(user_data_dir)
        for profile_dir in _profile_dirs(user_data_dir):
            try:
                text, reason = _read_text(profile_dir / BOOKMARKS_FILENAME)
            except (OSError, ValueError):
                continue  # Missing, being rewritten or structurally broken.
            if text is None:
                # Encoding failure is reported explicitly instead of a silent skip.
                profiles.append(
                    BrowserProfile(
                        kind=kind,
                        label=label,
                        user_data_dir=str(user_data_dir),
                        profile=profile_dir.name,
                        profile_name=_display_name(info_cache, profile_dir.name),
                        bookmark_count=0,
                        skip_reason=reason,
                    )
                )
                continue
            try:
                _, _, count, _, _ = _convert_shape(json.loads(text))
            except (ValueError, ApiError):
                continue  # Missing, being rewritten or structurally broken.
            if count == 0:
                continue
            profiles.append(
                BrowserProfile(
                    kind=kind,
                    label=label,
                    user_data_dir=str(user_data_dir),
                    profile=profile_dir.name,
                    profile_name=_display_name(info_cache, profile_dir.name),
                    bookmark_count=count,
                )
            )
    return profiles


def _convert_shape(document: object) -> tuple[list[ParsedNode], dict[str, int], int, int, int]:
    """Root nodes, skip counts, url nodes, roots declared and unusable roots.

    Every recognized permanent root (bookmark_bar / other / synced) is kept in
    bar, other, synced order, even when its body is empty; roots the file does
    not declare are not invented. A folder always carries its ``root_kind`` so
    the writer can match it on re-import. ``declared`` counts the roots the
    document named and ``unusable`` those of them that are not a usable
    folder: a declared-but-unusable root makes the document invalid, while a
    document with no ``roots`` at all keeps the "no structure" path.
    """
    roots_obj = document.get("roots") if isinstance(document, dict) else None
    root_nodes = roots_obj if isinstance(roots_obj, dict) else {}
    roots: list[ParsedNode] = []
    skipped: dict[str, int] = {}
    url_nodes = 0
    declared_roots = 0
    unusable_roots = 0
    for key in _ROOT_KEYS:
        present = key in root_nodes
        node = root_nodes.get(key)
        if not isinstance(node, dict):
            if present:
                declared_roots += 1
                unusable_roots += 1
            continue
        declared_roots += 1
        converted, count = _convert_node(node, skipped, fallback_name=key, root_kind=key)
        url_nodes += count
        if isinstance(converted, ParsedFolder):
            roots.append(converted)
        else:
            # A declared permanent root that is not a usable folder is a broken
            # document, not an absent or empty root.
            unusable_roots += 1
    return roots, skipped, url_nodes, declared_roots, unusable_roots


def _convert_node(
    node: object,
    skipped: dict[str, int],
    fallback_name: str = "",
    root_kind: str | None = None,
) -> tuple[ParsedNode | None, int]:
    """Convert one node to ``(node or None when skipped, url nodes below it)``.

    ``root_kind`` marks the three known permanent roots; it is kept only for
    those so the writer can match them by role on re-import.
    """
    if not isinstance(node, dict):
        return None, 0  # an absent or unusable root
    added_at = webkit_time_to_iso(node.get("date_added"))
    kind = node.get("type")
    if kind == "url":
        url = node.get("url")
        url = url.strip() if isinstance(url, str) else ""
        name = node.get("name")
        if normalize_or_skip(url, skipped) is None:
            return None, 1
        guid = node.get("guid")
        external_id = node.get("id")
        return (
            ParsedItem(
                url=url,
                title=name if isinstance(name, str) else "",
                added_at=added_at,
                external_id=str(external_id) if external_id is not None else None,
                external_guid=guid if isinstance(guid, str) and guid else None,
            ),
            1,
        )
    if kind == "folder":
        children_nodes = node.get("children")
        if not isinstance(children_nodes, list):
            raise ApiError(400, "invalid_source_structure", "浏览器书签目录缺少有效的子节点列表")
        children: list[ParsedNode] = []
        count = 0
        for child in children_nodes:
            if not isinstance(child, dict):
                count_skip(skipped, UNKNOWN_TYPE)  # a malformed entry counts as unknown
                continue
            converted, child_count = _convert_node(child, skipped)
            count += child_count
            if converted is not None:
                children.append(converted)
        name = node.get("name")
        external_id = node.get("id")
        guid = node.get("guid")
        return (
            ParsedFolder(
                name=name if isinstance(name, str) else fallback_name,
                children=children,
                external_id=str(external_id) if external_id is not None else "",
                added_at=added_at,
                root_kind=root_kind,
                external_guid=guid if isinstance(guid, str) and guid else None,
            ),
            count,
        )
    count_skip(skipped, UNKNOWN_TYPE)
    return None, 0


def _profile_dirs(user_data_dir: Path) -> list[Path]:
    try:
        directories = [entry for entry in user_data_dir.iterdir() if entry.is_dir()]
    except OSError:
        return []
    return sorted(directories, key=lambda entry: entry.name.lower())


def _display_name(info_cache: dict[str, Any], profile: str) -> str:
    """Name from ``Local State``; the directory name when there is none."""
    entry = info_cache.get(profile)
    name = entry.get("name") if isinstance(entry, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else profile


def _read_info_cache(user_data_dir: Path) -> dict[str, Any]:
    try:
        text, _ = _read_text(user_data_dir / LOCAL_STATE_FILENAME)
    except (OSError, ValueError):
        return {}
    if text is None:
        return {}  # an unreadable Local State degrades to the directory names
    try:
        document = json.loads(text)
    except ValueError:
        return {}
    profile = document.get("profile") if isinstance(document, dict) else None
    info_cache = profile.get("info_cache") if isinstance(profile, dict) else None
    return info_cache if isinstance(info_cache, dict) else {}


def _decode_bookmark_json_bytes(data: bytes) -> tuple[str | None, str | None]:
    """Decode bookmark JSON bytes: UTF-8 (with BOM) first, then GB18030.

    Returns ``(text, None)`` on success, ``(None, "encoding_failed")`` when the
    bytes are neither, so callers report the profile instead of guessing.
    """
    try:
        return data.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gb18030"), None
    except UnicodeDecodeError:
        pass
    return None, ENCODING_SKIP_REASON


def _read_text(path: Path) -> tuple[str | None, str | None]:
    return _decode_bookmark_json_bytes(path.read_bytes())
