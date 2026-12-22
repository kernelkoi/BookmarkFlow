"""Allowlisted, bounded HTTPS fetcher (IP-pinned by default, or explicit loopback HTTP proxy)."""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from app.services.web.content import MAX_INPUT_BYTES, ContentError, normalize_public_https_url

DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_REDIRECTS = 3
DEFAULT_MAX_CONCURRENCY = 2
USER_AGENT = "BookmarkFlow/0.2 (+local-only)"

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHUNK_SIZE = 16 * 1024


class FetchError(Exception):
    """Typed failure for controlled outbound fetches (never leaks secrets or raw URLs)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class PinnedRequest:
    """One validated HTTPS hop pinned to a verified public IP and original TLS hostname."""

    url: str
    hostname: str
    pinned_ip: str
    port: int
    path: str
    headers: Mapping[str, str]
    timeout_seconds: float
    max_bytes: int


@dataclass(frozen=True, slots=True)
class RawResponse:
    """Minimal raw HTTP response returned by a transport."""

    status_code: int
    headers: Mapping[str, str]
    body: bytes = b""


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Validated fetch outcome ready for offline HTML parsing and cache storage."""

    final_url: str
    status_code: int
    not_modified: bool
    body: bytes
    content_type: str
    etag: str | None
    last_modified: str | None


Resolver = Callable[[str, int], Sequence[str]]
Transport = Callable[[PinnedRequest], RawResponse]


_BLOCKED_V6_NETWORKS = (
    ipaddress.IPv6Network("64:ff9b::/96"),  # NAT64 well-known prefix
    ipaddress.IPv6Network("64:ff9b:1::/48"),  # NAT64 local-use prefix
    ipaddress.IPv6Network("2002::/16"),  # 6to4
    ipaddress.IPv6Network("2001::/32"),  # Teredo
)
_LOCAL_PROXY_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


def validate_local_proxy_url(raw: str | None) -> str | None:
    """Validate and normalize an explicit loopback HTTP proxy URL, or return None when empty."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = urlsplit(text)
    except ValueError:
        raise ValueError("抓取代理地址格式无效") from None
    if parsed.scheme.lower() != "http":
        raise ValueError("抓取代理仅支持本机 HTTP 代理（如 http://127.0.0.1:7897）")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("抓取代理不支持携带用户名或密码")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("抓取代理地址不能包含路径、查询参数或锚点")
    host = (parsed.hostname or "").lower()
    if host not in _LOCAL_PROXY_HOSTS:
        raise ValueError("抓取代理仅允许本机回环地址（127.0.0.1 / localhost / ::1）")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("抓取代理端口无效") from None
    if port is None or port < 1 or port > 65535:
        raise ValueError("抓取代理必须指定 1–65535 之间的端口")
    if host == "::1":
        return f"http://[::1]:{port}"
    return f"http://{host}:{port}"


def _validate_proxy_target_host(hostname: str) -> None:
    """Reject IP literals pointing to non-public space and obvious local/internal hostnames."""
    bare = hostname[1:-1] if hostname.startswith("[") and hostname.endswith("]") else hostname
    try:
        ipaddress.ip_address(bare)
    except ValueError:
        # Reject legacy/non-standard IPv4 forms such as 127.1, 0177.0.0.1, or 0x7f.0.0.1.
        try:
            socket.inet_aton(bare)
        except OSError:
            pass
        else:
            raise FetchError(
                "blocked_address", "目标地址解析到非公网或受限 IP，已拒绝访问"
            ) from None
        lower = bare.rstrip(".").lower()
        tld = lower.rsplit(".", 1)[-1] if "." in lower else ""
        if (
            not lower
            or lower == "localhost"
            or "." not in lower
            or tld.isdigit()
            or tld.startswith("0x")
            or lower.endswith(_BLOCKED_HOST_SUFFIXES)
        ):
            raise FetchError("blocked_address", "目标地址为本机或内网域名，已拒绝访问") from None
        return
    if not _is_public_ip(bare):
        raise FetchError("blocked_address", "目标地址解析到非公网或受限 IP，已拒绝访问")


def _is_public_ip(raw_ip: str) -> bool:
    """Return True only for globally routable unicast IP addresses."""
    try:
        addr = ipaddress.ip_address(raw_ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif any(addr in net for net in _BLOCKED_V6_NETWORKS):
            return False
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _default_resolver(hostname: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        ip = str(info[4][0])
        if ip not in seen:
            seen.append(ip)
    return seen


def _resolve_public_ip(hostname: str, resolver: Resolver) -> str:
    """Resolve ``hostname`` and verify every returned IP is public; return the pinned IP."""
    bare = hostname[1:-1] if hostname.startswith("[") and hostname.endswith("]") else hostname
    try:
        ipaddress.ip_address(bare)
        candidates: Sequence[str] = (bare,)
    except ValueError:
        try:
            candidates = resolver(bare, 443)
        except TimeoutError as exc:
            raise FetchError("timeout", "域名解析超时") from exc
        except OSError as exc:
            raise FetchError("dns_error", "域名解析失败") from exc

    if not candidates:
        raise FetchError("dns_error", "未解析到可用公网地址")
    for ip in candidates:
        if not _is_public_ip(ip):
            raise FetchError("blocked_address", "目标地址解析到非公网或受限 IP，已拒绝访问")
    return str(candidates[0])


def _parse_retry_after(raw: str | None) -> int | None:
    if not raw:
        return None
    stripped = raw.strip()
    if stripped.isascii() and stripped.isdigit():
        return max(0, min(int(stripped), 86_400))
    return None


def _header_get(headers: Mapping[str, str], key: str) -> str | None:
    target = key.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that dials ``pinned_ip`` directly while verifying TLS for ``hostname``."""

    def __init__(
        self,
        *,
        hostname: str,
        pinned_ip: str,
        port: int,
        timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        super().__init__(host=hostname, port=port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._sni_hostname = hostname

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._sni_hostname)
        except BaseException:
            raw_sock.close()
            raise


def _execute_https_request(
    conn: http.client.HTTPSConnection, request: PinnedRequest, deadline: float
) -> RawResponse:
    try:
        conn.request("GET", request.path, headers=dict(request.headers))
        resp = conn.getresponse()
        headers: dict[str, str] = {}
        for k, v in resp.getheaders():
            key = k.lower()
            headers[key] = f"{headers[key]}, {v}" if key in headers else v
        content_length = headers.get("content-length", "").strip()
        if content_length.isascii() and content_length.isdigit() and (
            int(content_length) > request.max_bytes
        ):
            raise FetchError("content_too_large", "响应体声明大小超过上限")

        chunks: list[bytes] = []
        total = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("timeout", "网络请求超时")
            if conn.sock is not None:
                conn.sock.settimeout(remaining)
            chunk = resp.read(_CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > request.max_bytes:
                raise FetchError("content_too_large", "响应体大小超过上限")
            chunks.append(chunk)
        return RawResponse(status_code=resp.status, headers=headers, body=b"".join(chunks))
    except FetchError:
        raise
    except TimeoutError as exc:
        raise FetchError("timeout", "网络请求超时") from exc
    except ssl.SSLError as exc:
        raise FetchError("tls_error", "TLS 证书校验失败") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise FetchError("network_error", "网络连接失败") from exc
    finally:
        conn.close()


def _create_ssl_context() -> ssl.SSLContext:
    """Create a strict TLS context combining OS roots and certifi CA bundle when available."""
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        return context
    cafile = certifi.where()
    if cafile:
        try:
            context.load_verify_locations(cafile=cafile)
        except OSError:
            pass
    return context


def _default_transport(request: PinnedRequest) -> RawResponse:
    """Direct TLS connection to ``request.pinned_ip``; ignores env proxies and cookies."""
    deadline = time.monotonic() + request.timeout_seconds
    context = _create_ssl_context()
    conn = _PinnedHTTPSConnection(
        hostname=request.hostname,
        pinned_ip=request.pinned_ip,
        port=request.port,
        timeout=request.timeout_seconds,
        context=context,
    )
    return _execute_https_request(conn, request, deadline)


def _make_proxy_transport(proxy_host: str, proxy_port: int) -> Transport:
    """Build an HTTPS CONNECT transport via an explicit loopback HTTP proxy."""

    def _transport(request: PinnedRequest) -> RawResponse:
        deadline = time.monotonic() + request.timeout_seconds
        context = _create_ssl_context()
        conn = http.client.HTTPSConnection(
            proxy_host,
            proxy_port,
            timeout=request.timeout_seconds,
            context=context,
        )
        conn.set_tunnel(request.hostname, request.port)
        return _execute_https_request(conn, request, deadline)

    return _transport


def _normalize_allowlist(allowed_urls: Sequence[str]) -> frozenset[str]:
    valid: set[str] = set()
    for raw in allowed_urls:
        try:
            normalized = normalize_public_https_url(raw, check_length=True)
        except ContentError:
            normalized = None
        if normalized is not None:
            valid.add(normalized)
    return frozenset(valid)


class SafeFetcher:
    """Controlled HTTPS fetcher enforcing allowlist, public-IP pinning, and strict budgets."""

    def __init__(
        self,
        *,
        allowed_urls: Sequence[str] = (),
        extra_allowlist_provider: Callable[[], frozenset[str]] | None = None,
        proxy_url: str | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = MAX_INPUT_BYTES,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        resolver: Resolver | None = None,
        transport: Transport | None = None,
    ) -> None:
        self._allowed = _normalize_allowlist(allowed_urls)
        self._extra_allowlist_provider = extra_allowlist_provider
        self._proxy_url = validate_local_proxy_url(proxy_url)
        self._timeout = max(0.1, float(timeout_seconds))
        self._max_bytes = max(1, int(max_bytes))
        self._max_redirects = max(0, int(max_redirects))
        self._semaphore = threading.BoundedSemaphore(max(1, int(max_concurrency)))
        self._resolver = resolver or _default_resolver
        if transport is not None:
            self._transport = transport
        elif self._proxy_url is not None:
            parsed_proxy = urlsplit(self._proxy_url)
            assert parsed_proxy.hostname is not None and parsed_proxy.port is not None
            self._transport = _make_proxy_transport(parsed_proxy.hostname, parsed_proxy.port)
        else:
            self._transport = _default_transport

    @property
    def proxy_url(self) -> str | None:
        return self._proxy_url

    @property
    def allowed_urls(self) -> frozenset[str]:
        if self._extra_allowlist_provider is None:
            return self._allowed
        extra = self._extra_allowlist_provider()
        if not extra:
            return self._allowed
        return self._allowed | _normalize_allowlist(tuple(extra))

    @contextmanager
    def acquire_slot(self) -> Iterator[None]:
        """Acquire a concurrency slot before starting a fetch or mutating target sequence."""
        if not self._semaphore.acquire(timeout=self._timeout):
            raise FetchError("concurrency_limited", "外联并发已达上限，请稍后重试")
        try:
            yield
        finally:
            self._semaphore.release()

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        accept: str = "text/html",
        _slot_acquired: bool = False,
    ) -> FetchResult:
        """Fetch an allowlisted public HTTPS URL with per-hop validation and IP pinning."""
        effective_allowed = self.allowed_urls
        if not effective_allowed:
            raise FetchError("network_disabled", "默认关闭外联，未配置允许访问的目标清单")

        current_url = self._validate_target(url, effective_allowed)
        deadline = time.monotonic() + self._timeout

        if _slot_acquired:
            return self._fetch_with_redirects(
                current_url,
                etag=etag,
                last_modified=last_modified,
                accept=accept,
                effective_allowed=effective_allowed,
                deadline=deadline,
            )
        with self.acquire_slot():
            return self._fetch_with_redirects(
                current_url,
                etag=etag,
                last_modified=last_modified,
                accept=accept,
                effective_allowed=effective_allowed,
                deadline=deadline,
            )

    def validate_url(self, url: str) -> str:
        """Validate an explicitly authorized document URL before browser rendering."""
        return self._validate_target(url)

    def validate_browser_request(self, raw_url: str, root_origin: tuple[str, str, int]) -> None:
        """Apply public-network and same-origin policy to a browser subresource request."""
        try:
            parsed = urlsplit(raw_url)
        except ValueError:
            raise FetchError("invalid_url", "浏览器子资源地址格式无效") from None
        host = (parsed.hostname or "").lower()
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 0)
        origin = (parsed.scheme.lower(), host, port)
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password or port != 443:
            raise FetchError("blocked_address", "浏览器子资源必须使用公开 HTTPS 443 地址")
        _validate_proxy_target_host(host)
        if origin != root_origin:
            self._validate_target(raw_url)
        if self._proxy_url is None:
            _resolve_public_ip(host, self._resolver)

    def _validate_target(
        self, raw_url: str, effective_allowed: frozenset[str] | None = None
    ) -> str:
        allowed = self.allowed_urls if effective_allowed is None else effective_allowed
        try:
            normalized = normalize_public_https_url(raw_url, check_length=True)
        except ContentError as exc:
            raise FetchError(exc.code, exc.message) from None
        if normalized is None:
            raise FetchError("invalid_url", "目标地址不是合法的公开 HTTPS 地址")
        if normalized not in allowed:
            raise FetchError("url_not_allowed", "目标地址不在允许访问清单中，已拒绝请求")
        return normalized

    def _check_current_grants(self, start_url: str, current_url: str) -> None:
        # Initial grants cap authority. Recheck the original and current targets
        # after queueing and DNS without holding a database lock over network I/O.
        if self._extra_allowlist_provider is not None:
            allowed = self.allowed_urls
            if start_url not in allowed or current_url not in allowed:
                raise FetchError("url_not_allowed", "网址授权已变更，请重新检查授权")

    def _fetch_with_redirects(
        self,
        start_url: str,
        *,
        etag: str | None,
        last_modified: str | None,
        accept: str,
        effective_allowed: frozenset[str],
        deadline: float,
    ) -> FetchResult:
        current_url = start_url
        for hop in range(self._max_redirects + 1):
            self._check_current_grants(start_url, current_url)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("timeout", "网络请求超时")

            parsed = urlsplit(current_url)
            hostname = parsed.hostname or ""
            if self._proxy_url is not None:
                _validate_proxy_target_host(hostname)
                pinned_ip = ""
            else:
                pinned_ip = _resolve_public_ip(hostname, self._resolver)
            self._check_current_grants(start_url, current_url)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError("timeout", "网络请求超时")

            headers: dict[str, str] = {
                "Host": parsed.netloc,
                "User-Agent": USER_AGENT,
                "Accept": accept,
                "Accept-Encoding": "identity",
                "Connection": "close",
            }
            if hop == 0:
                if etag:
                    headers["If-None-Match"] = etag
                if last_modified:
                    headers["If-Modified-Since"] = last_modified

            request = PinnedRequest(
                url=current_url,
                hostname=hostname,
                pinned_ip=pinned_ip,
                port=443,
                path=parsed.path or "/",
                headers=headers,
                timeout_seconds=remaining,
                max_bytes=self._max_bytes,
            )
            response = self._transport(request)

            if len(response.body) > self._max_bytes:
                raise FetchError("content_too_large", "响应体大小超过上限")

            encoding = (_header_get(response.headers, "content-encoding") or "").strip().lower()
            if encoding and encoding != "identity":
                raise FetchError("unsupported_encoding", "不支持压缩响应编码")

            if response.status_code in _REDIRECT_STATUSES:
                if hop >= self._max_redirects:
                    raise FetchError("too_many_redirects", "重定向次数超过上限")
                location = (_header_get(response.headers, "location") or "").strip()
                if not location:
                    raise FetchError("invalid_redirect", "重定向响应缺少 Location 头")
                try:
                    next_raw = urljoin(current_url, location)
                except ValueError:
                    raise FetchError("invalid_redirect", "重定向目标地址不合法") from None
                current_url = self._validate_target(next_raw, effective_allowed)
                continue

            return self._classify_response(current_url, response)

        raise FetchError("too_many_redirects", "重定向次数超过上限")

    def _classify_response(self, final_url: str, response: RawResponse) -> FetchResult:
        status = response.status_code
        resp_etag = _header_get(response.headers, "etag")
        resp_modified = _header_get(response.headers, "last-modified")
        content_type = _header_get(response.headers, "content-type") or ""

        if status == 304:
            return FetchResult(
                final_url=final_url,
                status_code=304,
                not_modified=True,
                body=b"",
                content_type=content_type,
                etag=resp_etag,
                last_modified=resp_modified,
            )
        if status == 200:
            return FetchResult(
                final_url=final_url,
                status_code=200,
                not_modified=False,
                body=response.body,
                content_type=content_type,
                etag=resp_etag,
                last_modified=resp_modified,
            )
        if status == 429:
            retry_after = _parse_retry_after(_header_get(response.headers, "retry-after"))
            raise FetchError(
                "rate_limited",
                "目标站点触发限流（HTTP 429）",
                status_code=429,
                retry_after=retry_after,
            )
        if status in (401, 403):
            raise FetchError(
                "access_denied",
                f"目标页面访问受限（HTTP {status}）",
                status_code=status,
            )
        if status in (404, 410):
            raise FetchError(
                "not_found",
                f"目标页面疑似失效（HTTP {status}）",
                status_code=status,
            )
        raise FetchError("http_error", f"目标页面返回异常状态（HTTP {status}）", status_code=status)
