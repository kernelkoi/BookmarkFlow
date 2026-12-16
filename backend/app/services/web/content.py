"""Pure offline HTML extraction into bounded, untrusted plain text and link evidence."""

from __future__ import annotations

import codecs
import hashlib
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_INPUT_BYTES = 1 << 20  # 1 MiB
MAX_TITLE_CHARS = 512
MAX_BODY_CHARS = 100_000
MAX_LINKS = 200
MAX_URL_CHARS = 2048
MAX_NESTING_DEPTH = 256
MAX_MARKUP_EVENTS = 100_000

_WHITESPACE_RE = re.compile(r"\s+")
_HIDDEN_STYLE_RE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE
)
_CONTROL_OR_FORBIDDEN_RE = re.compile(r"[\x00-\x1f\x7f\\]")
_ENCODED_CONTROL_RE = re.compile(r"%0[0-9a-f]|%1[0-9a-f]|%7f", re.IGNORECASE)
_CHARSET_PARAM_RE = re.compile(
    r"""^\s*([A-Za-z0-9!#$%&'*+.^_`|~-]+)\s*=\s*(?:"([^"]*)"|([^\s;"]+))\s*$"""
)

_VOID_TAGS = frozenset(
    {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }
)
_SKIP_TAGS = frozenset(
    {
        "script", "style", "noscript", "template", "form", "svg", "math",
        "nav", "aside", "footer", "iframe", "object", "embed", "canvas",
        "audio", "video", "select", "textarea", "button",
    }
)
_BLOCK_TAGS = frozenset(
    {
        "address", "article", "blockquote", "dd", "details", "dialog", "div",
        "dl", "dt", "fieldset", "figcaption", "figure", "h1", "h2", "h3",
        "h4", "h5", "h6", "header", "hgroup", "hr", "li", "main", "ol", "p",
        "pre", "section", "summary", "table", "tbody", "td", "tfoot", "th",
        "thead", "tr", "ul",
    }
)


class ContentError(Exception):
    """Typed failure for bounded offline HTML extraction."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PageLink:
    text: str
    url: str


@dataclass(frozen=True, slots=True)
class PageContent:
    title: str
    text: str
    links: tuple[PageLink, ...]
    digest: str


def _collapse_ws(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def _parse_content_type(content_type: str) -> str:
    """Validate media type is text/html and return the single declared charset (or utf-8)."""
    if not isinstance(content_type, str) or not content_type.strip():
        raise ContentError("unsupported_content_type", "缺少或无效的 Content-Type")
    parts = content_type.split(";")
    media_type = parts[0].strip().lower()
    if media_type != "text/html":
        raise ContentError("unsupported_content_type", "仅支持 text/html 内容类型")

    charset: str | None = None
    for raw_param in parts[1:]:
        param = raw_param.strip()
        if not param:
            continue
        match = _CHARSET_PARAM_RE.match(param)
        if match is None:
            continue
        name = match.group(1).lower()
        value = match.group(2) if match.group(2) is not None else match.group(3)
        if name == "charset":
            if charset is not None or not value:
                raise ContentError("invalid_encoding", "Content-Type 中存在重复或空的字符集声明")
            charset = value.strip()

    encoding = charset or "utf-8"
    try:
        codecs.lookup(encoding)
    except LookupError:
        raise ContentError("invalid_encoding", "不支持的字符编码") from None
    return encoding


def normalize_public_https_url(raw_url: str, *, check_length: bool = True) -> str | None:
    """Normalize an absolute https URL on standard port 443 with no credentials or query.

    Returns ``None`` if the URL is invalid or unsafe. Raises ``ContentError("content_too_large")``
    when ``check_length`` is True and the normalized URL exceeds ``MAX_URL_CHARS``.
    """
    if not isinstance(raw_url, str):
        return None
    candidate = raw_url.strip()
    if not candidate:
        return None
    if _CONTROL_OR_FORBIDDEN_RE.search(candidate) or _ENCODED_CONTROL_RE.search(candidate):
        return None
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None

    if parsed.scheme.lower() != "https":
        return None
    if not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if parsed.query or "?" in candidate:
        return None

    # Validate host and port strictly (reject empty port like 'example.com:' or garbage port).
    netloc = parsed.netloc
    if netloc.startswith("["):
        # IPv6 literal
        close = netloc.find("]")
        if close == -1:
            return None
        host = netloc[: close + 1].lower()
        rest = netloc[close + 1 :]
        if rest:
            if not rest.startswith(":"):
                return None
            port_str = rest[1:]
            if port_str != "443":
                return None
    else:
        if "[" in netloc or "]" in netloc:
            return None
        if ":" in netloc:
            host_part, _sep, port_str = netloc.partition(":")
            if port_str != "443":
                return None
            host = host_part.lower()
        else:
            host = netloc.lower()

    if not host or any(ch.isspace() for ch in host):
        return None
    try:
        _ = parsed.port
    except ValueError:
        return None

    path = parsed.path or "/"
    normalized = urlunsplit(("https", host, path, "", ""))
    if check_length and len(normalized) > MAX_URL_CHARS:
        raise ContentError("content_too_large", "链接地址长度超过上限")
    return normalized


def _resolve_link_href(base_url: str, href: str) -> str | None:
    """Resolve and validate an <a href> against ``base_url``, ignoring <base> tags."""
    if not isinstance(href, str):
        return None
    # Reject raw control chars, backslashes, or percent-encoded control chars before stripping.
    if _CONTROL_OR_FORBIDDEN_RE.search(href) or _ENCODED_CONTROL_RE.search(href):
        return None
    stripped = href.strip()
    if not stripped or stripped.startswith("#"):
        return None
    # Reject scheme-relative or explicit non-https / malformed schemes (e.g., https:relative).
    lower = stripped.lower()
    if lower.startswith("https:") and not lower.startswith("https://"):
        return None
    try:
        joined = urljoin(base_url, stripped)
    except ValueError:
        return None
    return normalize_public_https_url(joined, check_length=True)


def _is_hidden_attrs(attrs: list[tuple[str, str | None]]) -> bool:
    for name, value in attrs:
        key = name.lower()
        if key == "hidden":
            return True
        if key == "aria-hidden" and (value or "").strip().lower() == "true":
            return True
        if key == "style" and value and _HIDDEN_STYLE_RE.search(value):
            return True
    return False


class _Buffer:
    """Accumulates lines of visible text and ordered links for one region."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._current: list[str] = []
        self.links: list[PageLink] = []
        self._seen_urls: set[str] = set()
        self._total_chars: int = 0

    def add_text(self, text: str) -> None:
        if text:
            self._current.append(text)

    def break_line(self) -> None:
        if not self._current:
            return
        line = _collapse_ws("".join(self._current))
        self._current.clear()
        if line:
            self.lines.append(line)

    def add_link(self, url: str, text: str) -> None:
        if url in self._seen_urls:
            return
        self._seen_urls.add(url)
        self.links.append(PageLink(text=_collapse_ws(text), url=url))

    def finalize(self) -> tuple[str, tuple[PageLink, ...]]:
        self.break_line()
        text = "\n".join(self.lines)
        if len(text) > MAX_BODY_CHARS:
            raise ContentError("content_too_large", "页面正文长度超过上限")
        if len(self.links) > MAX_LINKS:
            raise ContentError("content_too_large", "页面链接数量超过上限")
        return text, tuple(self.links)


class _PageExtractor(HTMLParser):
    """Single-pass bounded HTML parser that extracts title, main/article/body text, and links."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._events = 0
        self._stack: list[tuple[str, bool, bool]] = []  # (tag, is_skip, is_head)
        self._skip_depth = 0
        self._head_depth = 0
        self._in_title = False
        self._title_parts: list[str] = []
        self._title_len = 0

        self._main_depth = 0
        self._article_depth = 0
        self._saw_main = False
        self._saw_article = False

        self._all_buf = _Buffer()
        self._main_buf = _Buffer()
        self._article_buf = _Buffer()

        # Active anchor stack: (resolved_url_or_None, text_parts)
        self._anchor_stack: list[tuple[str | None, list[str]]] = []

    def _tick(self) -> None:
        self._events += 1
        if self._events > MAX_MARKUP_EVENTS:
            raise ContentError("content_too_large", "页面标记数量超过上限")

    def _active_buffers(self) -> list[_Buffer]:
        bufs = [self._all_buf]
        if self._main_depth > 0:
            bufs.append(self._main_buf)
        if self._article_depth > 0:
            bufs.append(self._article_buf)
        return bufs

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._tick()
        t = tag.lower()
        if t == "br":
            if self._skip_depth == 0 and self._head_depth == 0:
                for buf in self._active_buffers():
                    buf.break_line()
            return

        if t in _VOID_TAGS:
            if t == "hr" and self._skip_depth == 0 and self._head_depth == 0:
                for buf in self._active_buffers():
                    buf.break_line()
            return

        if len(self._stack) >= MAX_NESTING_DEPTH:
            raise ContentError("content_too_large", "页面标签嵌套深度超过上限")

        is_head = t == "head"
        is_skip = (t in _SKIP_TAGS) or _is_hidden_attrs(attrs)
        self._stack.append((t, is_skip, is_head))
        if is_head:
            self._head_depth += 1
        if is_skip:
            self._skip_depth += 1

        if t == "title" and self._skip_depth == 0:
            self._in_title = True

        if self._skip_depth > 0 or self._head_depth > 0:
            return

        if t == "main":
            self._saw_main = True
            self._main_depth += 1
        elif t == "article":
            self._saw_article = True
            self._article_depth += 1

        if t in _BLOCK_TAGS:
            for buf in self._active_buffers():
                buf.break_line()

        if t == "a":
            href = ""
            for k, v in attrs:
                if k.lower() == "href" and v is not None:
                    href = v
                    break
            resolved = _resolve_link_href(self.base_url, href) if href else None
            self._anchor_stack.append((resolved, []))

    def handle_endtag(self, tag: str) -> None:
        self._tick()
        t = tag.lower()
        if t in _VOID_TAGS:
            return

        # Pop back to the matching tag if present on the stack.
        match_idx = -1
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == t:
                match_idx = idx
                break
        if match_idx == -1:
            return

        while len(self._stack) > match_idx:
            popped_tag, was_skip, was_head = self._stack.pop()
            if popped_tag == "title":
                self._in_title = False
            if self._skip_depth == 0 and self._head_depth == 0:
                if popped_tag == "a" and self._anchor_stack:
                    url, parts = self._anchor_stack.pop()
                    if url is not None:
                        link_text = "".join(parts)
                        for buf in self._active_buffers():
                            buf.add_link(url, link_text)
                if popped_tag in _BLOCK_TAGS:
                    for buf in self._active_buffers():
                        buf.break_line()
                if popped_tag == "main" and self._main_depth > 0:
                    self._main_depth -= 1
                elif popped_tag == "article" and self._article_depth > 0:
                    self._article_depth -= 1
            if was_skip:
                self._skip_depth -= 1
            if was_head:
                self._head_depth -= 1

    def handle_data(self, data: str) -> None:
        self._tick()
        if not data:
            return
        if self._in_title:
            self._title_parts.append(data)
            return
        if self._skip_depth > 0 or self._head_depth > 0:
            return
        for buf in self._active_buffers():
            buf.add_text(data)
        if self._anchor_stack:
            self._anchor_stack[-1][1].append(data)

    def handle_comment(self, data: str) -> None:
        self._tick()

    def handle_decl(self, decl: str) -> None:
        self._tick()

    def handle_pi(self, data: str) -> None:
        self._tick()

    def unknown_decl(self, data: str) -> None:
        self._tick()

    def result(self) -> PageContent:
        title = _collapse_ws("".join(self._title_parts))
        if len(title) > MAX_TITLE_CHARS:
            raise ContentError("content_too_large", "页面标题长度超过上限")

        # Prefer <main>, then <article>, falling back to the whole visible document.
        chosen_text = ""
        chosen_links: tuple[PageLink, ...] = ()
        if self._saw_main:
            chosen_text, chosen_links = self._main_buf.finalize()
        if not chosen_text and self._saw_article:
            chosen_text, chosen_links = self._article_buf.finalize()
        if not chosen_text:
            chosen_text, chosen_links = self._all_buf.finalize()

        if not chosen_text:
            raise ContentError("empty_content", "页面没有可提取的可见正文")

        payload = json.dumps(
            {
                "title": title,
                "text": chosen_text,
                "links": [[link.text, link.url] for link in chosen_links],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        return PageContent(title=title, text=chosen_text, links=chosen_links, digest=digest)


def extract_page(data: bytes, *, url: str, content_type: str) -> PageContent:
    """Parse bounded static HTML bytes into plain text, ordered links, and a stable digest."""
    if not isinstance(data, (bytes, bytearray)):
        raise ContentError("invalid_encoding", "输入必须是字节序列")
    if len(data) > MAX_INPUT_BYTES:
        raise ContentError("content_too_large", "页面字节数超过 1 MiB 上限")

    normalized_url = normalize_public_https_url(url, check_length=True)
    if normalized_url is None:
        raise ContentError("invalid_url", "页面地址不合法或不在允许的公开 HTTPS 范围内")

    encoding = _parse_content_type(content_type)
    try:
        html_text = bytes(data).decode(encoding, errors="strict")
    except (UnicodeDecodeError, LookupError):
        raise ContentError("invalid_encoding", "页面内容无法按声明编码解码") from None

    # Guard against malformed markup floods (e.g. hundreds of thousands of '<').
    if html_text.count("<") > MAX_MARKUP_EVENTS:
        raise ContentError("content_too_large", "页面标记数量超过上限")

    extractor = _PageExtractor(normalized_url)
    extractor.feed(html_text)
    extractor.close()
    return extractor.result()
