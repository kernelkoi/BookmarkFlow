"""Pure offline deterministic extractors for CSS Selector, JSON API, RSS/Atom, and text diffs."""

from __future__ import annotations

import codecs
import difflib
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

from app.services.web.content import (
    MAX_BODY_CHARS,
    MAX_INPUT_BYTES,
    MAX_LINKS,
    MAX_MARKUP_EVENTS,
    MAX_NESTING_DEPTH,
    ContentError,
    normalize_public_https_url,
)

MAX_SELECTOR_CHARS = 200
MAX_SELECTOR_STEPS = 16
MAX_JSON_PATH_CHARS = 200
MAX_DIFF_EXCERPT_CHARS = 2000

_WHITESPACE_RE = re.compile(r"\s+")
_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE
)
_CHARSET_PARAM_RE = re.compile(
    r"""^\s*([A-Za-z0-9!#$%&'*+.^_`|~-]+)\s*=\s*(?:"([^"]*)"|([^\s;"]+))\s*$"""
)
_SIMPLE_SELECTOR_RE = re.compile(
    r"""
    ^(?P<tag>[A-Za-z][A-Za-z0-9_-]*|\*)?
    (?P<rest>(?:(?:\#[A-Za-z0-9_-]+)|(?:\.[A-Za-z0-9_-]+)|(?:\[[A-Za-z0-9_-]+(?:=(?:"[^"]*"|'[^']*'|[^\]]+))?\]))*)$
    """,
    re.VERBOSE,
)
_SELECTOR_PART_RE = re.compile(
    r"""\#(?P<id>[A-Za-z0-9_-]+)|
        \.(?P<cls>[A-Za-z0-9_-]+)|
        \[(?P<attr>[A-Za-z0-9_-]+)(?:=(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<uq>[^\]]+)))?\]""",
    re.VERBOSE,
)
_JSON_SEGMENT_RE = re.compile(r"""^([A-Za-z0-9_$-]+)?((?:\[\d+\])*)$""")
_XML_FORBIDDEN_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XML_FORBIDDEN_TEXT_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

_VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }
)
_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "template", "svg", "math", "iframe", "object", "embed"}
)


@dataclass(frozen=True, slots=True)
class RssEntry:
    key: str
    title: str
    url: str
    summary: str
    published: str


@dataclass(frozen=True, slots=True)
class _SimpleSelector:
    tag: str | None  # None or "*" means any tag
    elem_id: str | None
    classes: frozenset[str]
    attrs: tuple[tuple[str, str | None], ...]


@dataclass(frozen=True, slots=True)
class _SelectorStep:
    combinator: str  # "root" | "descendant" | "child"
    simple: _SimpleSelector


@dataclass(frozen=True, slots=True)
class _ElementNode:
    tag: str
    elem_id: str | None
    classes: frozenset[str]
    attrs: dict[str, str]


def _collapse_ws(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _decode_bytes(raw_bytes: bytes, content_type: str, *, allowed_media: frozenset[str]) -> str:
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ContentError("invalid_input", "响应内容必须为字节流")
    if len(raw_bytes) > MAX_INPUT_BYTES:
        raise ContentError("content_too_large", "响应体积超过上限")
    if not isinstance(content_type, str) or not content_type.strip():
        raise ContentError("unsupported_content_type", "缺少或无效的 Content-Type")
    parts = content_type.split(";")
    media = parts[0].strip().lower()
    if media not in allowed_media and not any(
        media.endswith(suffix) for suffix in allowed_media if suffix.startswith("+")
    ):
        raise ContentError("unsupported_content_type", f"不支持的内容类型：{media}")

    charset: str | None = None
    for raw_param in parts[1:]:
        param = raw_param.strip()
        if not param:
            continue
        m = _CHARSET_PARAM_RE.match(param)
        if m is None:
            continue
        if m.group(1).lower() == "charset":
            val = m.group(2) if m.group(2) is not None else m.group(3)
            if charset is not None or not val:
                raise ContentError("invalid_encoding", "Content-Type 中字符集声明无效")
            charset = val.strip()

    encoding = charset or "utf-8"
    try:
        codecs.lookup(encoding)
    except LookupError:
        raise ContentError("invalid_encoding", "不支持的字符编码") from None
    try:
        return bytes(raw_bytes).decode(encoding, errors="strict")
    except UnicodeDecodeError:
        raise ContentError("invalid_encoding", "响应内容无法按声明编码解码") from None


def _parse_simple_selector(token: str) -> _SimpleSelector:
    m = _SIMPLE_SELECTOR_RE.match(token)
    if m is None or not token:
        raise ContentError("selector_invalid", f"不支持的 CSS 选择器片段：{token}")
    tag_raw = m.group("tag")
    tag = None if (not tag_raw or tag_raw == "*") else tag_raw.lower()
    rest = m.group("rest") or ""
    elem_id: str | None = None
    classes: set[str] = set()
    attrs: list[tuple[str, str | None]] = []
    for part in _SELECTOR_PART_RE.finditer(rest):
        if part.group("id") is not None:
            if elem_id is not None:
                raise ContentError("selector_invalid", f"选择器包含多个 ID：{token}")
            elem_id = part.group("id")
        elif part.group("cls") is not None:
            classes.add(part.group("cls"))
        elif part.group("attr") is not None:
            attr_name = part.group("attr").lower()
            attr_val = (
                part.group("dq")
                if part.group("dq") is not None
                else part.group("sq")
                if part.group("sq") is not None
                else part.group("uq")
            )
            attrs.append((attr_name, attr_val))
    return _SimpleSelector(tag=tag, elem_id=elem_id, classes=frozenset(classes), attrs=tuple(attrs))


def parse_css_selector_list(selector: str) -> tuple[tuple[_SelectorStep, ...], ...]:
    """Parse a bounded CSS selector list (supports tag, #id, .class, [attr=val], space, >)."""
    raw = selector.strip()
    if not raw or len(raw) > MAX_SELECTOR_CHARS:
        raise ContentError("selector_invalid", "CSS 选择器不能为空且不能超过 200 个字符")
    chains: list[tuple[_SelectorStep, ...]] = []
    for branch in raw.split(","):
        text = branch.strip()
        if not text:
            raise ContentError("selector_invalid", "CSS 选择器存在空分支")
        spaced = re.sub(r"\s*>\s*", " > ", text)
        tokens = spaced.split()
        steps: list[_SelectorStep] = []
        pending_combinator = "root"
        for tok in tokens:
            if tok == ">":
                if not steps or pending_combinator == "child":
                    raise ContentError("selector_invalid", f"无效的 CSS 子选择器语法：{text}")
                pending_combinator = "child"
                continue
            simple = _parse_simple_selector(tok)
            comb = pending_combinator if steps else "root"
            steps.append(_SelectorStep(combinator=comb, simple=simple))
            pending_combinator = "descendant"
        if not steps or pending_combinator == "child":
            raise ContentError("selector_invalid", f"无效的 CSS 选择器：{text}")
        if len(steps) > MAX_SELECTOR_STEPS:
            raise ContentError(
                "selector_invalid", f"CSS 选择器层级不能超过 {MAX_SELECTOR_STEPS} 级"
            )
        chains.append(tuple(steps))
    return tuple(chains)


def _matches_simple(node: _ElementNode, sel: _SimpleSelector) -> bool:
    if sel.tag is not None and node.tag != sel.tag:
        return False
    if sel.elem_id is not None and node.elem_id != sel.elem_id:
        return False
    if sel.classes and not sel.classes.issubset(node.classes):
        return False
    for attr_name, attr_val in sel.attrs:
        if attr_name not in node.attrs:
            return False
        if attr_val is not None and node.attrs[attr_name] != attr_val:
            return False
    return True


def _matches_chain(stack: list[_ElementNode], chain: tuple[_SelectorStep, ...]) -> bool:
    if not stack or not chain:
        return False
    if not _matches_simple(stack[-1], chain[-1].simple):
        return False

    memo: dict[tuple[int, int], bool] = {}

    def _match_prefix(stack_idx: int, step_idx: int) -> bool:
        if step_idx == 0:
            return True
        key = (stack_idx, step_idx)
        cached = memo.get(key)
        if cached is not None:
            return cached
        combinator = chain[step_idx].combinator
        prev_simple = chain[step_idx - 1].simple
        result = False
        if combinator == "child":
            parent_idx = stack_idx - 1
            if parent_idx >= 0 and _matches_simple(stack[parent_idx], prev_simple):
                result = _match_prefix(parent_idx, step_idx - 1)
        else:
            for anc_idx in range(stack_idx - 1, -1, -1):
                if _matches_simple(stack[anc_idx], prev_simple) and _match_prefix(
                    anc_idx, step_idx - 1
                ):
                    result = True
                    break
        memo[key] = result
        return result

    return _match_prefix(len(stack) - 1, len(chain) - 1)


class _SelectorHTMLParser(HTMLParser):
    def __init__(self, chains: tuple[tuple[_SelectorStep, ...], ...]) -> None:
        super().__init__(convert_charrefs=True)
        self._chains = chains
        self._stack: list[_ElementNode] = []
        self._skip_depth = 0
        self._match_depths: list[int] = []
        self._current_chunks: list[str] = []
        self.blocks: list[str] = []
        self._events = 0
        self._total_chars = 0

    def _tick(self) -> None:
        self._events += 1
        if self._events > MAX_MARKUP_EVENTS:
            raise ContentError("content_too_large", "HTML 标记数量超过安全上限")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tick()
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs if k}
        hidden = (
            t in _SKIP_TAGS
            or "hidden" in attr_map
            or attr_map.get("aria-hidden", "").strip().lower() == "true"
            or bool(_HIDDEN_STYLE_RE.search(attr_map.get("style", "")))
        )
        if t in _VOID_TAGS:
            return
        if len(self._stack) >= MAX_NESTING_DEPTH:
            raise ContentError("content_too_large", "HTML 嵌套深度超过安全上限")
        if self._skip_depth > 0 or hidden:
            self._skip_depth += 1
            self._stack.append(_ElementNode(tag=t, elem_id=None, classes=frozenset(), attrs={}))
            return

        classes = frozenset(c for c in attr_map.get("class", "").split() if c)
        node = _ElementNode(
            tag=t,
            elem_id=attr_map.get("id") or None,
            classes=classes,
            attrs=attr_map,
        )
        self._stack.append(node)
        if not self._match_depths and any(
            _matches_chain(self._stack, chain) for chain in self._chains
        ):
            self._match_depths.append(len(self._stack))
            self._current_chunks = []

    def handle_endtag(self, tag: str) -> None:
        self._tick()
        t = tag.lower()
        if t in _VOID_TAGS or not self._stack:
            return
        # Pop matching tag (tolerant to minor unclosed HTML tags).
        pop_idx = -1
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i].tag == t:
                pop_idx = i
                break
        if pop_idx == -1:
            return
        while len(self._stack) > pop_idx:
            depth = len(self._stack)
            if self._match_depths and self._match_depths[-1] == depth:
                self._match_depths.pop()
                text = _collapse_ws(" ".join(self._current_chunks))
                self._current_chunks = []
                if text:
                    self._total_chars += len(text)
                    if self._total_chars > MAX_BODY_CHARS:
                        raise ContentError("content_too_large", "选中区域正文长度超过上限")
                    self.blocks.append(text)
            self._stack.pop()
            if self._skip_depth > 0:
                self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not self._match_depths:
            return
        cleaned = _collapse_ws(data)
        if cleaned:
            self._current_chunks.append(cleaned)


def extract_selector_text(raw_bytes: bytes, content_type: str, selector: str) -> tuple[str, str]:
    """Extract normalized visible text matching ``selector`` from HTML bytes."""
    chains = parse_css_selector_list(selector)
    html_text = _decode_bytes(raw_bytes, content_type, allowed_media=frozenset({"text/html"}))
    parser = _SelectorHTMLParser(chains)
    parser.feed(html_text)
    parser.close()
    combined = "\n".join(parser.blocks).strip()
    return combined, _sha256_text(combined)


def parse_json_path(path: str) -> list[tuple[str | None, list[int]]]:
    cleaned = path.strip()
    if not cleaned:
        return []
    if len(cleaned) > MAX_JSON_PATH_CHARS:
        raise ContentError("invalid_json_path", "JSON 路径长度超过 200 字符")
    if cleaned.startswith("$."):
        cleaned = cleaned[2:]
    elif cleaned == "$":
        return []

    steps = []
    for segment in cleaned.split("."):
        if not segment:
            raise ContentError("invalid_json_path", f"无效的 JSON 路径：{path}")
        m = _JSON_SEGMENT_RE.match(segment)
        if m is None:
            raise ContentError("invalid_json_path", f"不支持的 JSON 路径片段：{segment}")
        key = m.group(1)
        indices = [int(idx) for idx in re.findall(r"\[(\d+)\]", m.group(2) or "")]
        steps.append((key, indices))
    return steps


def _resolve_json_path(data: Any, path: str) -> Any:
    current = data
    for key, indices in parse_json_path(path):
        if key:
            if not isinstance(current, dict) or key not in current:
                raise ContentError("json_path_not_found", f"JSON 字段不存在：{path}")
            current = current[key]
        for idx in indices:
            if not isinstance(current, list) or idx < 0 or idx >= len(current):
                raise ContentError("json_path_not_found", f"JSON 数组下标越界：{path}")
            current = current[idx]
    return current


def extract_json_value(raw_bytes: bytes, content_type: str, json_path: str = "") -> tuple[str, str]:
    """Parse bounded JSON response and extract canonical text for ``json_path``."""
    text = _decode_bytes(
        raw_bytes,
        content_type,
        allowed_media=frozenset({"application/json", "+json", "text/plain"}),
    )
    try:
        parsed = json.loads(text)
    except RecursionError as exc:
        raise ContentError("content_too_large", "JSON 嵌套深度超过安全上限") from exc
    except ValueError as exc:
        raise ContentError("invalid_json", "响应不是合法的 JSON 格式") from exc

    # Iteratively bound JSON nesting depth before path traversal or serialization.
    json_stack: list[tuple[Any, int]] = [(parsed, 1)]
    while json_stack:
        item, depth = json_stack.pop()
        if depth > MAX_NESTING_DEPTH:
            raise ContentError("content_too_large", "JSON 嵌套深度超过安全上限")
        if isinstance(item, dict):
            for v in item.values():
                if isinstance(v, (dict, list)):
                    json_stack.append((v, depth + 1))
        elif isinstance(item, list):
            for v in item:
                if isinstance(v, (dict, list)):
                    json_stack.append((v, depth + 1))

    target = _resolve_json_path(parsed, json_path)
    if isinstance(target, (dict, list)):
        try:
            canonical = json.dumps(target, ensure_ascii=False, sort_keys=True, indent=2)
        except RecursionError as exc:
            raise ContentError("content_too_large", "JSON 嵌套深度超过安全上限") from exc
    elif target is None:
        canonical = "null"
    elif isinstance(target, bool):
        canonical = "true" if target else "false"
    else:
        canonical = str(target)
    if len(canonical) > MAX_BODY_CHARS:
        raise ContentError("content_too_large", "提取的 JSON 字段体积超过上限")
    return canonical, _sha256_text(canonical)


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _child_text(elem: ET.Element, *names: str) -> str:
    wanted = set(names)
    for child in elem:
        if _local_tag(child.tag) in wanted:
            text = "".join(child.itertext())
            cleaned = _collapse_ws(text)
            if cleaned:
                return cleaned
    return ""


def _resolve_rss_link(base_url: str, raw_href: str) -> str:
    href = raw_href.strip()
    if not href:
        return base_url
    try:
        joined = urljoin(base_url, href)
        normalized = normalize_public_https_url(joined, check_length=True)
    except (ValueError, ContentError):
        return base_url
    return normalized or base_url


def extract_rss_entries(raw_bytes: bytes, content_type: str, base_url: str) -> list[RssEntry]:
    """Safely parse RSS 2.0 or Atom XML (blocking DOCTYPE/ENTITY) into bounded entries."""
    if len(raw_bytes) > MAX_INPUT_BYTES:
        raise ContentError("content_too_large", "RSS 响应体积超过上限")
    if _XML_FORBIDDEN_RE.search(raw_bytes):
        raise ContentError("unsafe_xml", "RSS/XML 包含禁止的 DOCTYPE 或实体声明")
    xml_text = _decode_bytes(
        raw_bytes,
        content_type,
        allowed_media=frozenset(
            {
                "application/rss+xml",
                "application/atom+xml",
                "application/xml",
                "text/xml",
                "+xml",
                "text/plain",
            }
        ),
    )
    if _XML_FORBIDDEN_TEXT_RE.search(xml_text):
        raise ContentError("unsafe_xml", "RSS/XML 包含禁止的 DOCTYPE 或实体声明")
    try:
        root = ET.fromstring(xml_text)
    except RecursionError as exc:
        raise ContentError("content_too_large", "RSS/XML 嵌套深度超过安全上限") from exc
    except ET.ParseError as exc:
        raise ContentError("invalid_xml", "响应不是合法的 RSS/Atom XML") from exc

    # Bound element count and nesting depth iteratively to prevent CPU/memory abuse.
    stack: list[tuple[ET.Element, int]] = [(root, 1)]
    elem_count = 0
    while stack:
        elem, depth = stack.pop()
        elem_count += 1
        if elem_count > MAX_MARKUP_EVENTS or depth > MAX_NESTING_DEPTH:
            raise ContentError("content_too_large", "RSS/XML 元素数量或嵌套深度超过安全上限")
        for child in elem:
            stack.append((child, depth + 1))

    entries: list[RssEntry] = []
    seen_keys: set[str] = set()
    root_name = _local_tag(root.tag)

    raw_items: list[ET.Element] = []
    if root_name == "rss":
        for child in root:
            if _local_tag(child.tag) == "channel":
                raw_items.extend(c for c in child if _local_tag(c.tag) == "item")
    elif root_name == "feed":
        raw_items.extend(c for c in root if _local_tag(c.tag) == "entry")
    elif root_name == "rdf":
        raw_items.extend(c for c in root if _local_tag(c.tag) == "item")
    else:
        raise ContentError("invalid_rss", "无法识别的 RSS/Atom 根元素")

    for item in raw_items:
        if len(entries) >= MAX_LINKS:
            break
        title = _child_text(item, "title")
        link = _child_text(item, "link")
        if not link:
            for child in item:
                if _local_tag(child.tag) == "link":
                    href = (child.attrib.get("href") or "").strip()
                    rel = (child.attrib.get("rel") or "alternate").strip().lower()
                    if href and rel in ("alternate", ""):
                        link = href
                        break
        resolved_url = _resolve_rss_link(base_url, link)
        guid = _child_text(item, "guid", "id")
        summary = _child_text(item, "description", "summary", "content")[:400]
        published = _child_text(item, "pubdate", "updated", "published")
        key = guid or (resolved_url if link else "") or _sha256_text(f"{title}|{summary}")
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        entries.append(
            RssEntry(
                key=key,
                title=title or resolved_url,
                url=resolved_url,
                summary=summary,
                published=published,
            )
        )
    return entries


def build_text_diff(
    before_text: str,
    after_text: str,
    *,
    max_chars: int = MAX_DIFF_EXCERPT_CHARS,
) -> tuple[str, str, str]:
    """Compute a concise human summary and bounded before/after excerpts for diff viewing."""
    before_lines = [line.strip() for line in before_text.splitlines() if line.strip()]
    after_lines = [line.strip() for line in after_text.splitlines() if line.strip()]
    matcher = difflib.SequenceMatcher(None, before_lines, after_lines)

    removed: list[str] = []
    added: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed.extend(before_lines[i1:i2])
        if tag in ("replace", "insert"):
            added.extend(after_lines[j1:j2])

    summary = f"新增 {len(added)} 处，移除 {len(removed)} 处"
    before_excerpt = "\n".join(removed)[:max_chars] if removed else before_text[:max_chars]
    after_excerpt = "\n".join(added)[:max_chars] if added else after_text[:max_chars]
    return summary, before_excerpt, after_excerpt
