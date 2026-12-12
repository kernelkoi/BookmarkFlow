"""LLM client (D12): OpenAI-compatible API for summary/tags/embeddings.

Configuration (env vars, no secrets in repo):
    BOOKMARKFLOW_LLM_BASE_URL  e.g. https://api.openai.com/v1
    BOOKMARKFLOW_LLM_API_KEY
    BOOKMARKFLOW_LLM_MODEL     lightweight model for summary/tags
    BOOKMARKFLOW_EMBED_MODEL   embedding model (optional, defaults above)

Graceful degradation: without credentials every call returns
{"ok": False, "error": "LLM not configured"} so the rest of the
system keeps working (FTS search, health, MCP tools).
"""

import os
from dataclasses import dataclass
from typing import Optional

from openai import OpenAI

BASE_URL = os.environ.get("BOOKMARKFLOW_LLM_BASE_URL", "")
API_KEY = os.environ.get("BOOKMARKFLOW_LLM_API_KEY", "")
MODEL = os.environ.get("BOOKMARKFLOW_LLM_MODEL", "gpt-4o-mini")
EMBED_MODEL = os.environ.get("BOOKMARKFLOW_EMBED_MODEL", "text-embedding-3-small")

_client: Optional[OpenAI] = None
_configured = bool(BASE_URL and API_KEY)


def is_configured() -> bool:
    return _configured


def _get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(base_url=BASE_URL or None, api_key=API_KEY or None)
    return _client


@dataclass
class LLMResult:
    ok: bool
    text: str = ""
    error: str = ""


def summarize(text: str, max_words: int = 60) -> LLMResult:
    """Generate a short summary of a webpage's main content."""
    if not _configured:
        return LLMResult(False, error="LLM not configured (set BOOKMARKFLOW_LLM_*)")
    try:
        resp = _get_client().chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "用一句简洁的中文概括下面网页正文的核心内容，"
                    f"不超过{max_words}字，只输出摘要本身。",
                },
                {"role": "user", "content": text[:8000]},
            ],
            temperature=0.3,
            max_tokens=200,
        )
        return LLMResult(True, text=resp.choices[0].message.content.strip())
    except Exception as e:
        return LLMResult(False, error=f"summary failed: {e}")


def tag(text: str, max_tags: int = 5) -> LLMResult:
    """Suggest concise tags for a webpage."""
    if not _configured:
        return LLMResult(False, error="LLM not configured (set BOOKMARKFLOW_LLM_*)")
    try:
        resp = _get_client().chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "system",
                    "content": f"为下面网页推荐最多{max_tags}个简短中文标签，"
                    "用英文逗号分隔，只输出标签本身。",
                },
                {"role": "user", "content": text[:8000]},
            ],
            temperature=0.2,
            max_tokens=100,
        )
        return LLMResult(True, text=resp.choices[0].message.content.strip())
    except Exception as e:
        return LLMResult(False, error=f"tagging failed: {e}")


def embed(text: str) -> Optional[list[float]]:
    """Get an embedding vector; None when unavailable."""
    if not _configured:
        return None
    try:
        resp = _get_client().embeddings.create(model=EMBED_MODEL, input=text[:8000])
        return resp.data[0].embedding
    except Exception:
        return None