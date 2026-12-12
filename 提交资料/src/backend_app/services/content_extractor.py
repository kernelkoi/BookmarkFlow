"""Webpage content extraction (D11).

L1 lightweight access: HTTP fetch + trafilatura main-content extraction.
"""

import time
from dataclasses import dataclass

import httpx

try:
    import trafilatura
except ImportError:  # pragma: no cover
    trafilatura = None  # type: ignore[assignment]


@dataclass
class ExtractedContent:
    url: str
    title: str
    text: str
    word_count: int
    ok: bool
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "title": self.title,
            "text": self.text,
            "word_count": self.word_count,
            "ok": self.ok,
            "error": self.error,
        }


def extract(url: str, timeout: float = 20.0) -> ExtractedContent:
    """Fetch a public webpage and extract its main content.

    L1 layer: static pages and technical docs. Dynamic pages (JS-rendered)
    are out of scope until V0.3 brings Playwright.
    """
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "BookmarkFlow/0.1 (+local personal bookmark manager)"
        )
    }
    try:
        resp = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
    except Exception as e:
        return ExtractedContent(url, "", "", 0, ok=False, error=f"fetch failed: {e}")

    if trafilatura is not None:
        try:
            text = trafilatura.extract(
                resp.text, url=url, include_comments=False, include_tables=False
            )
            title = trafilatura.extract_metadata(resp.text).title if text else ""
        except Exception:
            text, title = None, ""
    else:  # degraded mode
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(resp.text, "lxml")
        text = soup.get_text(" ", strip=True)[:20000]
        title = soup.title.get_text(strip=True) if soup.title else ""

    if not text:
        return ExtractedContent(url, title or "", "", 0, ok=False, error="no main content")

    return ExtractedContent(
        url=url,
        title=title or "",
        text=text,
        word_count=len(text.split()),
        ok=True,
    )