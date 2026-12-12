"""URL normalization and classification (design section 4)."""

from urllib.parse import parse_qsl, urlencode, urlsplit

from app.services.library.types import count_skip

ACCEPTED_SCHEMES = {"http", "https", "file", "ftp", "ftps", "javascript"}
TRACKING_PARAMS = {  # matched case-insensitively
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "utm_referrer",
    "utm_name",
    "fbclid",
    "gclid",
    "dclid",
    "yclid",
    "msclkid",
    "twclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "_ga",
    "_gl",
}

REJECT_EMPTY_URL = "empty_url"
REJECT_INVALID_URL = "invalid_url"
REJECT_UNSUPPORTED_SCHEME = "unsupported_scheme"

REJECT_MESSAGES = {
    REJECT_EMPTY_URL: "地址为空",
    REJECT_INVALID_URL: "地址格式不合法",
    REJECT_UNSUPPORTED_SCHEME: (
        "不支持的地址协议，只接受 http、https、ftp、ftps、file 和 javascript"
    ),
}

_DEFAULT_PORTS = {"http": 80, "https": 443}


def classify_url(url: str) -> tuple[str | None, str | None]:
    """Return ``(url_norm, reject_reason)``; exactly one of the two is set. Never raises."""
    stripped = url.strip()
    if not stripped:
        return None, REJECT_EMPTY_URL
    try:
        scheme = urlsplit(stripped).scheme
    except ValueError:
        return None, REJECT_INVALID_URL
    if scheme not in ACCEPTED_SCHEMES:
        return None, REJECT_UNSUPPORTED_SCHEME
    if scheme not in _DEFAULT_PORTS:
        return stripped, None
    try:
        return _normalize_http(stripped), None
    except ValueError:
        return None, REJECT_INVALID_URL


def normalize_url(url: str) -> str:
    """Canonical form of an accepted URL, or ``""`` when the URL is rejected."""
    url_norm, _ = classify_url(url)
    return url_norm or ""


def normalize_or_skip(url: str, skipped: dict[str, int]) -> str | None:
    """Normalize ``url``; a rejected URL is counted in ``skipped`` by reason and gives None."""
    url_norm, reason = classify_url(url)
    if url_norm is None:
        assert reason is not None  # classify_url sets exactly one of the two
        count_skip(skipped, reason)
    return url_norm


def _normalize_http(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        raise ValueError("missing host")
    host = _normalize_host(host)
    port = parts.port
    netloc = f"[{host}]" if ":" in host else host
    if parts.username is not None or parts.password is not None:
        userinfo = parts.username or ""
        if parts.password is not None:
            userinfo = f"{userinfo}:{parts.password}"
        netloc = f"{userinfo}@{netloc}"
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        netloc = f"{netloc}:{port}"
    query = urlencode(_clean_query(parts.query))
    suffix = f"?{query}" if query else ""
    return f"{parts.scheme}://{netloc}{parts.path or '/'}{suffix}"


def _normalize_host(host: str) -> str:
    """``urlsplit().hostname`` already lowercases; non-ASCII names are folded to IDNA."""
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValueError("invalid host name") from None


def _clean_query(query: str) -> list[tuple[str, str]]:
    """Drop tracking parameters, then sort by key; the sort is stable for repeated keys."""
    pairs = [
        (key, value)
        for key, value in parse_qsl(query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS
    ]
    pairs.sort(key=lambda pair: pair[0])
    return pairs
