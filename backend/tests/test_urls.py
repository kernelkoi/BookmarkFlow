"""URL normalization and classification (design section 4)."""

import pytest

from app.services.library.urls import (
    ACCEPTED_SCHEMES,
    REJECT_MESSAGES,
    TRACKING_PARAMS,
    classify_url,
    normalize_or_skip,
    normalize_url,
)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # Scheme and host are lower-cased; the default port and the fragment are dropped.
        ("HTTP://Example.COM/", "http://example.com/"),
        ("https://EXAMPLE.com:443/path", "https://example.com/path"),
        ("https://example.com:0443/x", "https://example.com/x"),
        ("https://example.com:80/", "https://example.com:80/"),
        ("http://example.com:80", "http://example.com/"),
        ("http://example.com:8080/", "http://example.com:8080/"),
        ("http://example.com/a/b#section-2", "http://example.com/a/b"),
        ("http://example.com?q=1", "http://example.com/?q=1"),
        # Tracking parameters are dropped; the rest is sorted by key.
        ("http://example.com/?utm_source=feed&id=7", "http://example.com/?id=7"),
        ("http://example.com/?UTM_Source=x&FBCLID=y&b=2&a=1", "http://example.com/?a=1&b=2"),
        ("http://example.com/?z=1&a=2&m=3", "http://example.com/?a=2&m=3&z=1"),
        ("http://example.com/?fbclid=abc", "http://example.com/"),
        ("http://example.com/?a=2&a=1&b=1&a=3", "http://example.com/?a=2&a=1&a=3&b=1"),
        ("http://example.com/?b=&a", "http://example.com/?a=&b="),
        ("http://example.com/path?b=2&a=1#x", "http://example.com/path?a=1&b=2"),
        # Surrounding whitespace, IDN, credentials and IPv6 literals.
        ("  https://example.com/padded  ", "https://example.com/padded"),
        ("http://例え.example.com/Path", "http://xn--r8jz45g.example.com/Path"),
        ("http://xn--r8jz45g.example.com/Path", "http://xn--r8jz45g.example.com/Path"),
        ("http://user:pw@Example.com/x", "http://user:pw@example.com/x"),
        ("http://[2001:DB8::1]:80/x", "http://[2001:db8::1]/x"),
    ],
)
def test_http_urls_are_canonicalized(url: str, expected: str) -> None:
    assert classify_url(url) == (expected, None)
    assert normalize_url(url) == expected


def test_meaningful_parameters_and_paths_are_kept_apart() -> None:
    by_id = {number: normalize_url(f"https://example.com/page?id={number}") for number in (1, 2)}
    assert by_id[1] == "https://example.com/page?id=1"
    assert by_id[2] == "https://example.com/page?id=2"
    assert normalize_url("https://example.com/Path") != normalize_url("https://example.com/path")
    assert normalize_url("https://example.com/page?extra&id=1") == (
        "https://example.com/page?extra=&id=1"
    )


@pytest.mark.parametrize(
    "url",
    [
        "javascript:(function(){alert(1)})()",
        "file:///C:/Users/synthetic/help.html#top",
        "ftp://Files.Example.org:21/pub/",
        "ftps://example.org/private/",
        "  javascript:void(0)  ",
    ],
)
def test_non_http_urls_are_kept_as_stripped_text(url: str) -> None:
    assert classify_url(url) == (url.strip(), None)
    assert normalize_url(url) == url.strip()


@pytest.mark.parametrize(
    "url",
    [
        "place:sort=8",
        "data:text/html,hi",
        "vbscript:msgbox(1)",
        "chrome://settings/",
        "about:blank",
        "example.com/without/scheme",
        "//example.com/protocol-relative",
    ],
)
def test_unsupported_schemes_are_rejected(url: str) -> None:
    assert classify_url(url) == (None, "unsupported_scheme")
    assert normalize_url(url) == ""


@pytest.mark.parametrize(
    "url",
    [
        "http://[::1",
        "http://example.com:abc/",
        "http://example.com:99999/",
        "http://example.com:0x50/",
        "http:///no-host",
        "https:host-only",
        "http://",
        "http://例え..example.com/",
    ],
)
def test_malformed_urls_are_rejected_without_raising(url: str) -> None:
    assert classify_url(url) == (None, "invalid_url")
    assert normalize_url(url) == ""


@pytest.mark.parametrize("url", ["", "   ", "\t\n"])
def test_empty_urls_are_rejected(url: str) -> None:
    assert classify_url(url) == (None, "empty_url")


def test_exactly_one_result_is_set_for_every_kind_of_url() -> None:
    urls = [
        "https://example.com/",
        "HTTPS://EXAMPLE.COM:443/#top",
        "javascript:void(0)",
        "file:///C:/x",
        "place:sort=8",
        "",
        "http://[::1",
        "http://example.com:1/",
    ]
    for url in urls:
        url_norm, reason = classify_url(url)
        assert bool(url_norm) != bool(reason), url


def test_normalize_or_skip_counts_rejections() -> None:
    skipped: dict[str, int] = {}
    assert normalize_or_skip("https://example.com/#top", skipped) == "https://example.com/"
    assert skipped == {}
    assert normalize_or_skip("place:sort=8", skipped) is None
    assert normalize_or_skip("", skipped) is None
    assert normalize_or_skip("place:sort=2", skipped) is None
    assert skipped == {"unsupported_scheme": 2, "empty_url": 1}


def test_accepted_schemes_and_tracking_params_match_the_design() -> None:
    assert ACCEPTED_SCHEMES == {"http", "https", "file", "ftp", "ftps", "javascript"}
    assert TRACKING_PARAMS == {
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


def test_every_reject_reason_has_a_message() -> None:
    assert set(REJECT_MESSAGES) == {"empty_url", "invalid_url", "unsupported_scheme"}
    assert all(message.strip() for message in REJECT_MESSAGES.values())
