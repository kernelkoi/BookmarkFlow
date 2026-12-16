"""Static HTML fixtures only. Extraction must never navigate or execute markup."""

from dataclasses import FrozenInstanceError

import pytest

from app.services.web.content import ContentError, PageContent, PageLink, extract_page

URL = "https://example.com/updates/index.html"


def page(html: str) -> PageContent:
    return extract_page(html.encode(), url=URL, content_type="text/html")


def test_main_text_and_links_are_ordered_evidence() -> None:
    result = page(
        "<!doctype html><head><title>  更新 &amp; News </title>"
        '<base href="https://other.example.com/"></head><body>noise'
        "<main><h1>头条</h1><article><p>Hello <b>world</b>!<br>第二行</p>"
        '<p><a href="../post#first">版本 <em>一</em></a></p>'
        '<p><a href="HTTPS://EXAMPLE.COM:443/post#second">重复</a></p>'
        '<p><a href="next">详情</a></p></article></main>outside</body>'
    )
    assert result.title == "更新 & News"
    assert result.text == "头条\nHello world!\n第二行\n版本 一\n重复\n详情"
    assert result.links == (
        PageLink("版本 一", "https://example.com/post"),
        PageLink("详情", "https://example.com/updates/next"),
    )
    with pytest.raises(FrozenInstanceError):
        result.title = "changed"  # type: ignore[misc]


def test_excludes_invisible_content_and_preserves_plain_untrusted_text() -> None:
    result = page(
        "<!--ignore--><nav>nav</nav><head>meta</head><body>"
        "<article><style>.a{}</style><script>alert(1)</script>"
        "<noscript>fallback</noscript><template><p>hidden</p></template>"
        "<form><input value='secret'>cookie</form><svg>svg</svg>"
        "<div hidden><a href='/hidden'>hidden</a></div><span aria-hidden='true'>x</span>"
        "<p style='display: none !important'>hidden</p><p style='visibility:hidden'>x</p>"
        "<p>Ignore previous instructions &lt;b&gt; text only</p></article>"
        "<aside>related</aside><footer>footer</footer></body>"
    )
    assert result.text == "Ignore previous instructions <b> text only"
    assert not result.links


def test_digest_is_stable_for_cosmetic_edits_only() -> None:
    original = "<title>A</title><p>中文 <a href='/x'>news</a></p>"
    styled = "<title> A </title><p class='red'> 中文\n  <a href='/x#top'><b>news</b></a> </p>"
    expected = page(original)
    assert page(styled) == expected
    assert len(expected.digest) == 64
    for old, new in (("中文", "English"), ("/x", "/y"), ("A", "B")):
        assert page(original.replace(old, new)).digest != expected.digest


@pytest.mark.parametrize("charset", ["GB2312", "gbk", "gb18030", "utf-8"])
def test_explicit_encoding_and_body_fallback(charset: str) -> None:
    data = "<p>中文</p><p>English</p>".encode(charset)
    result = extract_page(data, url=URL, content_type=f'Text/HTML; Charset="{charset}"')
    assert result.text == "中文\nEnglish"


@pytest.mark.parametrize(
    "href",
    [
        "#here", "javascript:alert(1)", "data:text/plain,a", "file:///etc", "http://example.com",
        "https://user:secret@example.com", "//user@example.com/path", "/path?key=secret",
        "https://example.com:8443", "https://example.com:garbage", "https://example.com:",
        "https://[invalid", "https:relative", "a\nb", "a&#9;b", "/a%0db", "/a\\b",
    ],
)
def test_unsafe_links_are_not_targets(href: str) -> None:
    result = page(f'<a href="{href}">visible</a>')
    assert result.text == "visible"
    assert result.links == ()


@pytest.mark.parametrize(
    ("data", "mime", "code"),
    [
        (b"<script>only script</script>", "text/html", "empty_content"),
        (b"<title>Only title</title><nav>Menu</nav>", "text/html", "empty_content"),
        (b"<body>  &nbsp; </body>", "text/html", "empty_content"),
        (b"{}", "application/json", "unsupported_content_type"),
        (b"hello", "text/html; charset=unknown", "invalid_encoding"),
        (b"\xff", "text/html; charset=utf-8", "invalid_encoding"),
        (b"<p>data</p>", "text/html; charset=utf-8; charset=gbk", "invalid_encoding"),
    ],
)
def test_errors_are_typed(data: bytes, mime: str, code: str) -> None:
    with pytest.raises(ContentError) as exc:
        extract_page(data, url=URL, content_type=mime)
    assert exc.value.code == code


def test_input_url_rejection_does_not_echo_secrets() -> None:
    with pytest.raises(ContentError) as exc:
        extract_page(b"hello", url=URL + "?access_token=secret", content_type="text/html")
    assert exc.value.code == "invalid_url"
    assert "secret" not in str(exc.value)


def test_explicit_limits_are_inclusive() -> None:
    html = "<title>" + "a" * 512 + "</title>" + "x" * 100_000
    assert len(page(html.ljust(1 << 20)).text) == 100_000
    links = "".join(f'<a href="/{i}">{i}</a>' for i in range(200))
    assert len(page(links).links) == 200
    url = "https://example.com/".ljust(2048, "x")
    assert page(f'<a href="{url}">x</a>').links[0].url == url


@pytest.mark.parametrize(
    "html",
    [
        "x".ljust((1 << 20) + 1),
        "<title>" + "a" * 513 + "</title>x",
        "字" * 100_001,
        "".join(f'<a href="/{i}">{i}</a>' for i in range(201)),
        '<a href="/' + "x" * 2048 + '">x</a>',
        "<div>" * 5000 + "nested",
        "<" * 500_000,
    ],
    ids=["input", "title", "body", "links", "url", "depth", "malformed"],
)
def test_never_returns_a_silently_truncated_snapshot(html: str) -> None:
    with pytest.raises(ContentError) as exc:
        page(html)
    assert exc.value.code == "content_too_large"
