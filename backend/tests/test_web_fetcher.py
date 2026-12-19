"""Offline injected-transport tests for the allowlisted, IP-pinned HTTPS fetcher."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.web.fetcher import FetchError, PinnedRequest, RawResponse, SafeFetcher

PUBLIC_IP = "93.184.216.34"
URL_A = "https://example.com/news"
URL_B = "https://example.com/news/v2"


def _public_resolver(_host: str, _port: int) -> list[str]:
    return [PUBLIC_IP]


def test_revoked_while_waiting_for_slot_never_reaches_dns() -> None:
    checked = threading.Event()
    grants = {URL_A}
    resolved = []

    def provider() -> frozenset[str]:
        snapshot = frozenset(grants)
        checked.set()
        return snapshot

    fetcher = SafeFetcher(
        max_concurrency=1,
        extra_allowlist_provider=provider,
        resolver=lambda host, port: resolved.append(host) or [PUBLIC_IP],
        transport=lambda req: pytest.fail("revoked target reached transport"),
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        with fetcher.acquire_slot():
            pending = pool.submit(fetcher.fetch, URL_A)
            assert checked.wait(3)
            grants.clear()
        with pytest.raises(FetchError, match="授权") as exc:
            pending.result(timeout=3)
    assert exc.value.code == "url_not_allowed"
    assert not resolved


@pytest.mark.parametrize("change", ["dns", "start", "target", "new_grant"])
def test_grants_can_only_shrink_during_a_fetch(change: str) -> None:
    grants = {URL_A} if change == "new_grant" else {URL_A, URL_B}
    calls: list[str] = []

    def resolver(host: str, port: int) -> list[str]:
        if change == "dns":
            grants.clear()
        return [PUBLIC_IP]

    def transport(request: PinnedRequest) -> RawResponse:
        calls.append(request.url)
        if change == "new_grant":
            grants.add(URL_B)
        else:
            grants.discard(URL_A if change == "start" else URL_B)
        return RawResponse(302, {"Location": URL_B})

    fetcher = SafeFetcher(
        extra_allowlist_provider=lambda: frozenset(grants), resolver=resolver, transport=transport
    )
    with pytest.raises(FetchError) as exc:
        fetcher.fetch(URL_A)
    assert exc.value.code == "url_not_allowed"
    assert calls == ([] if change == "dns" else [URL_A])


def test_default_fetcher_refuses_all_outbound_requests() -> None:
    called = False

    def transport(_req: PinnedRequest) -> RawResponse:
        nonlocal called
        called = True
        return RawResponse(200, {"content-type": "text/html"}, b"<p>ok</p>")

    fetcher = SafeFetcher(resolver=_public_resolver, transport=transport)
    with pytest.raises(FetchError) as exc:
        fetcher.fetch(URL_A)
    assert exc.value.code == "network_disabled"
    assert not called


@pytest.mark.parametrize(
    ("bad_url", "expected_code"),
    [
        ("http://example.com/news", "invalid_url"),
        ("https://example.com:8443/news", "invalid_url"),
        ("https://user:pass@example.com/news", "invalid_url"),
        ("https://example.com/news?token=secret", "invalid_url"),
        ("https://example.com/other", "url_not_allowed"),
    ],
)
def test_rejects_unlisted_or_non_public_https_targets(bad_url: str, expected_code: str) -> None:
    fetcher = SafeFetcher(
        allowed_urls=[URL_A],
        resolver=_public_resolver,
        transport=lambda _r: RawResponse(200, {"content-type": "text/html"}, b"<p>ok</p>"),
    )
    with pytest.raises(FetchError) as exc:
        fetcher.fetch(bad_url)
    assert exc.value.code == expected_code
    assert "secret" not in str(exc.value)


@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::10.0.0.1",
    ],
)
def test_blocks_private_loopback_and_special_ips(bad_ip: str) -> None:
    called = False

    def transport(_req: PinnedRequest) -> RawResponse:
        nonlocal called
        called = True
        return RawResponse(200, {"content-type": "text/html"}, b"<p>ok</p>")

    fetcher = SafeFetcher(
        allowed_urls=[URL_A],
        resolver=lambda _h, _p: [PUBLIC_IP, bad_ip],
        transport=transport,
    )
    with pytest.raises(FetchError) as exc:
        fetcher.fetch(URL_A)
    assert exc.value.code == "blocked_address"
    assert not called


def test_pins_verified_ip_sends_identity_encoding_and_conditional_headers() -> None:
    seen: list[PinnedRequest] = []

    def transport(req: PinnedRequest) -> RawResponse:
        seen.append(req)
        return RawResponse(
            200,
            {"Content-Type": "text/html; charset=utf-8", "ETag": '"v1"', "Last-Modified": "Mon"},
            b"<p>hello</p>",
        )

    fetcher = SafeFetcher(allowed_urls=[URL_A], resolver=_public_resolver, transport=transport)
    result = fetcher.fetch(URL_A, etag='"v0"', last_modified="Sun")
    assert result.status_code == 200
    assert not result.not_modified
    assert result.body == b"<p>hello</p>"
    assert result.etag == '"v1"'
    assert result.last_modified == "Mon"
    assert len(seen) == 1
    req = seen[0]
    assert req.pinned_ip == PUBLIC_IP
    assert req.hostname == "example.com"
    assert req.headers["Accept-Encoding"] == "identity"
    assert req.headers["If-None-Match"] == '"v0"'
    assert req.headers["If-Modified-Since"] == "Sun"
    assert "Cookie" not in req.headers


def test_redirects_are_validated_per_hop_and_bounded() -> None:
    # Hop to an allowlisted URL succeeds.
    def transport_ok(req: PinnedRequest) -> RawResponse:
        if req.path == "/news":
            return RawResponse(302, {"Location": "/news/v2"})
        return RawResponse(200, {"Content-Type": "text/html"}, b"<p>v2</p>")

    fetcher_ok = SafeFetcher(
        allowed_urls=[URL_A, URL_B], resolver=_public_resolver, transport=transport_ok
    )
    res = fetcher_ok.fetch(URL_A)
    assert res.final_url == URL_B
    assert res.body == b"<p>v2</p>"

    # Hop to an unallowlisted URL is blocked.
    fetcher_blocked = SafeFetcher(
        allowed_urls=[URL_A], resolver=_public_resolver, transport=transport_ok
    )
    with pytest.raises(FetchError) as exc:
        fetcher_blocked.fetch(URL_A)
    assert exc.value.code == "url_not_allowed"

    # Infinite redirect loop stops at max_redirects.
    fetcher_loop = SafeFetcher(
        allowed_urls=[URL_A],
        max_redirects=2,
        resolver=_public_resolver,
        transport=lambda _r: RawResponse(302, {"Location": URL_A}),
    )
    with pytest.raises(FetchError) as exc_loop:
        fetcher_loop.fetch(URL_A)
    assert exc_loop.value.code == "too_many_redirects"

    # Malformed IPv6 Location header returns typed invalid_redirect, not ValueError.
    fetcher_bad_loc = SafeFetcher(
        allowed_urls=[URL_A],
        resolver=_public_resolver,
        transport=lambda _r: RawResponse(302, {"Location": "https://[invalid"}),
    )
    with pytest.raises(FetchError) as exc_bad_loc:
        fetcher_bad_loc.fetch(URL_A)
    assert exc_bad_loc.value.code == "invalid_redirect"


def test_rejects_compressed_or_oversized_responses() -> None:
    fetcher_gzip = SafeFetcher(
        allowed_urls=[URL_A],
        resolver=_public_resolver,
        transport=lambda _r: RawResponse(200, {"Content-Encoding": "gzip"}, b"abc"),
    )
    with pytest.raises(FetchError) as exc_gzip:
        fetcher_gzip.fetch(URL_A)
    assert exc_gzip.value.code == "unsupported_encoding"

    fetcher_big = SafeFetcher(
        allowed_urls=[URL_A],
        max_bytes=10,
        resolver=_public_resolver,
        transport=lambda _r: RawResponse(200, {"Content-Type": "text/html"}, b"01234567890"),
    )
    with pytest.raises(FetchError) as exc_big:
        fetcher_big.fetch(URL_A)
    assert exc_big.value.code == "content_too_large"


def test_classifies_304_429_403_and_404() -> None:
    def make(status: int, headers: dict[str, str] | None = None) -> SafeFetcher:
        return SafeFetcher(
            allowed_urls=[URL_A],
            resolver=_public_resolver,
            transport=lambda _r: RawResponse(status, headers or {}),
        )

    res304 = make(304, {"ETag": '"v1"'}).fetch(URL_A, etag='"v1"')
    assert res304.not_modified and res304.status_code == 304

    with pytest.raises(FetchError) as e429:
        make(429, {"Retry-After": "120"}).fetch(URL_A)
    assert e429.value.code == "rate_limited" and e429.value.retry_after == 120

    with pytest.raises(FetchError) as e403:
        make(403).fetch(URL_A)
    assert e403.value.code == "access_denied" and e403.value.status_code == 403

    with pytest.raises(FetchError) as e404:
        make(404).fetch(URL_A)
    assert e404.value.code == "not_found" and e404.value.status_code == 404


def test_enforces_concurrency_limit() -> None:
    entered = threading.Event()
    release = threading.Event()

    def slow_transport(_req: PinnedRequest) -> RawResponse:
        entered.set()
        release.wait(timeout=2.0)
        return RawResponse(200, {"Content-Type": "text/html"}, b"<p>done</p>")

    fetcher = SafeFetcher(
        allowed_urls=[URL_A],
        timeout_seconds=0.15,
        max_concurrency=1,
        resolver=_public_resolver,
        transport=slow_transport,
    )
    t = threading.Thread(target=fetcher.fetch, args=(URL_A,))
    t.start()
    try:
        assert entered.wait(timeout=1.0)
        with pytest.raises(FetchError) as exc:
            fetcher.fetch(URL_A)
        assert exc.value.code == "concurrency_limited"
    finally:
        release.set()
        t.join(timeout=2.0)
        time.sleep(0.01)
