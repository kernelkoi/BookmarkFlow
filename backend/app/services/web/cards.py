"""Knowledge cards: offline excerpt, authorized model adapter, and evidence verification."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError

OFFLINE_METHOD = "offline_excerpt"
OFFLINE_VERSION = "v1"
MODEL_METHOD = "model"

MAX_SUMMARY_CHARS = 1000
MAX_TAGS = 8
MAX_TAG_CHARS = 32
MAX_EVIDENCE_ITEMS = 5
MAX_EVIDENCE_CHARS = 500

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？.!?])\s+|\n+")
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,20}|[\u4e00-\u9fff]{2,8}")


class CardError(Exception):
    """Typed error for card validation, fabricated evidence, or model adapter failures."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ModelInput:
    """Strict minimal payload passed to a model adapter: title and visible body only."""

    title: str
    body: str


@dataclass(frozen=True, slots=True)
class ModelCardDraft:
    """Structured output returned by a model adapter before evidence verification."""

    summary: str
    tags: tuple[str, ...]
    evidence: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class KnowledgeCardView:
    id: int
    resource_id: int
    snapshot_id: int
    url: str
    method: str
    version: str
    is_offline_excerpt: bool
    summary: str
    tags: tuple[str, ...]
    evidence: tuple[str, ...]
    created_at: int


@dataclass(frozen=True, slots=True)
class CardGenerationOutcome:
    card: KnowledgeCardView | None
    from_cache: bool
    stale_discarded: bool


ModelAdapter = Callable[[ModelInput], ModelCardDraft]


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离竞赛模式（第 4 版库）")


def verify_evidence(body: str, evidence: Sequence[str]) -> tuple[str, ...]:
    """Ensure every evidence quote is an exact verbatim substring of ``body``."""
    if not evidence or isinstance(evidence, (str, bytes)):
        raise CardError("invalid_evidence", "知识卡片必须至少包含一条原文证据列表")
    verified: list[str] = []
    seen: set[str] = set()
    for raw in evidence:
        if not isinstance(raw, str):
            raise CardError("invalid_evidence", "证据项必须是文本")
        quote = raw.strip()
        if not quote:
            raise CardError("invalid_evidence", "证据项不能为空")
        if len(quote) > MAX_EVIDENCE_CHARS:
            raise CardError("invalid_evidence", "单条证据长度超过上限")
        if quote not in body:
            raise CardError("fabricated_evidence", "检测到原文中不存在的伪造证据，已拒绝保存")
        if quote not in seen:
            seen.add(quote)
            verified.append(quote)
        if len(verified) > MAX_EVIDENCE_ITEMS:
            raise CardError("invalid_evidence", "证据条数超过上限")
    if not verified:
        raise CardError("invalid_evidence", "知识卡片必须至少包含一条原文证据")
    return tuple(verified)


def _validate_draft(
    body: str, draft: ModelCardDraft
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    summary = (draft.summary or "").strip() if isinstance(draft.summary, str) else ""
    if not summary:
        raise CardError("invalid_card", "卡片摘要不能为空")
    if len(summary) > MAX_SUMMARY_CHARS:
        raise CardError("invalid_card", "卡片摘要长度超过上限")

    if isinstance(draft.tags, (str, bytes)):
        raise CardError("invalid_card", "标签必须是字符串列表")
    tags: list[str] = []
    seen_tags: set[str] = set()
    for raw_tag in draft.tags:
        if not isinstance(raw_tag, str):
            raise CardError("invalid_card", "标签必须是文本")
        tag = raw_tag.strip()
        if not tag:
            continue
        if len(tag) > MAX_TAG_CHARS:
            raise CardError("invalid_card", "单个标签长度超过上限")
        lowered = tag.lower()
        if lowered not in seen_tags:
            seen_tags.add(lowered)
            tags.append(tag)
        if len(tags) > MAX_TAGS:
            raise CardError("invalid_card", "标签数量超过上限")

    evidence = verify_evidence(body, draft.evidence)
    return summary, tuple(tags), evidence


def build_offline_excerpt(title: str, body: str) -> ModelCardDraft:
    """Deterministic offline excerpt with verbatim quotes from ``body`` and no model call."""
    segments = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(body) if seg.strip()]
    if not segments:
        segments = [body.strip()[:MAX_EVIDENCE_CHARS]]

    evidence: list[str] = []
    for seg in segments:
        quote = seg[:MAX_EVIDENCE_CHARS].strip()
        if quote and quote in body and quote not in evidence:
            evidence.append(quote)
        if len(evidence) >= 3:
            break
    if not evidence:
        fallback = body[: min(len(body), MAX_EVIDENCE_CHARS)]
        evidence = [fallback]

    lead = " ".join(evidence[:2])
    prefix = "[离线摘录] "
    summary = prefix + lead[: MAX_SUMMARY_CHARS - len(prefix)]

    # Extract simple frequency-ordered candidate tags from title + lead text.
    counts: dict[str, tuple[int, str]] = {}
    for token in _TOKEN_RE.findall(f"{title} {lead}"):
        key = token.lower()
        prev_count, prev_display = counts.get(key, (0, token))
        counts[key] = (prev_count + 1, prev_display)
    ranked = sorted(counts.values(), key=lambda item: (-item[0], item[1]))
    tags = tuple(display[:MAX_TAG_CHARS] for _, display in ranked[:5])
    return ModelCardDraft(summary=summary, tags=tags, evidence=tuple(evidence))


def _row_to_card(row: sqlite3.Row) -> KnowledgeCardView:
    method = str(row["method"])
    return KnowledgeCardView(
        id=int(row["id"]),
        resource_id=int(row["resource_id"]),
        snapshot_id=int(row["snapshot_id"]),
        url=str(row["url"]),
        method=method,
        version=str(row["version"]),
        is_offline_excerpt=(method == OFFLINE_METHOD),
        summary=str(row["summary"]),
        tags=tuple(str(t) for t in json.loads(row["tags"])),
        evidence=tuple(str(e) for e in json.loads(row["evidence"])),
        created_at=int(row["created_at"]),
    )


def _load_active_card(
    conn: sqlite3.Connection,
    *,
    resource_id: int,
    snapshot_id: int,
    method: str,
    version: str,
) -> KnowledgeCardView | None:
    row = conn.execute(
        """
        SELECT c.id, t.resource_id, c.snapshot_id, t.url, c.method, c.version,
               c.summary, c.tags, c.evidence, c.created_at
        FROM knowledge_cards c
        JOIN page_snapshots s ON s.id = c.snapshot_id
        JOIN page_targets t ON t.id = s.target_id AND t.snapshot_id = s.id
        JOIN resources r ON r.id = t.resource_id AND r.url = t.url
        WHERE t.resource_id = ? AND c.snapshot_id = ? AND c.method = ? AND c.version = ?
        """,
        (resource_id, snapshot_id, method, version),
    ).fetchone()
    return _row_to_card(row) if row is not None else None


def list_resource_cards(db: Database, resource_id: int) -> list[KnowledgeCardView]:
    """List verified cards belonging to the current active generation of ``resource_id``."""
    _require_v4(db)
    with db.read_snapshot() as conn:
        rows = conn.execute(
            """
            SELECT c.id, t.resource_id, c.snapshot_id, t.url, c.method, c.version,
                   c.summary, c.tags, c.evidence, c.created_at
            FROM knowledge_cards c
            JOIN page_snapshots s ON s.id = c.snapshot_id
            JOIN page_targets t ON t.id = s.target_id AND t.snapshot_id = s.id
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            WHERE t.resource_id = ?
            ORDER BY c.id DESC
            """,
            (resource_id,),
        ).fetchall()
        return [_row_to_card(row) for row in rows]


def generate_knowledge_card(
    db: Database,
    resource_id: int,
    *,
    use_model: bool = False,
    model_authorized: bool = False,
    model_version: str = "model-v1",
    adapter: ModelAdapter | None = None,
    force: bool = False,
    now_fn: Callable[[], int] | None = None,
) -> CardGenerationOutcome:
    """Generate (or return cached) knowledge card for a resource's active snapshot.

    - Defaults to offline excerpt (``method='offline_excerpt'``) with zero model calls.
    - Model mode requires explicit ``model_authorized=True`` and an injected ``adapter``;
      the adapter receives ONLY ``ModelInput(title, body)`` with no cookies, headers, or config.
    - Every evidence quote is verified as a verbatim substring of the snapshot body before
      persistence; fabricated evidence is rejected without writing to the database.
    """
    _require_v4(db)
    if use_model:
        if not model_authorized:
            raise ApiError(403, "model_not_authorized", "未授权调用模型，已拒绝执行模型分析")
        if adapter is None:
            raise ApiError(400, "model_adapter_missing", "未配置可用的模型适配器")
        method = MODEL_METHOD
        version = model_version.strip() or "model-v1"
    else:
        method = OFFLINE_METHOD
        version = OFFLINE_VERSION

    clock = now_fn or (lambda: int(time.time()))

    # Phase 1: short read transaction to locate active snapshot and check cache.
    with db.read_snapshot() as conn:
        snap_row = conn.execute(
            """
            SELECT t.id AS target_id, t.url, s.id AS snapshot_id, s.title, s.body
            FROM page_targets t
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            JOIN page_snapshots s ON s.id = t.snapshot_id AND s.target_id = t.id
            WHERE t.resource_id = ?
            """,
            (resource_id,),
        ).fetchone()
        if snap_row is None:
            raise ApiError(
                404, "snapshot_not_found", f"资源 {resource_id} 尚无有效的已抓取页面快照"
            )
        target_id = int(snap_row["target_id"])
        expected_url = str(snap_row["url"])
        snapshot_id = int(snap_row["snapshot_id"])
        snap_title = str(snap_row["title"])
        snap_body = str(snap_row["body"])

        if not force:
            cached = _load_active_card(
                conn,
                resource_id=resource_id,
                snapshot_id=snapshot_id,
                method=method,
                version=version,
            )
            if cached is not None:
                return CardGenerationOutcome(card=cached, from_cache=True, stale_discarded=False)

    # Phase 2: offline excerpt or authorized model call + evidence verification outside DB tx.
    if use_model:
        assert adapter is not None
        draft = adapter(ModelInput(title=snap_title, body=snap_body))
    else:
        draft = build_offline_excerpt(snap_title, snap_body)

    summary, tags, evidence = _validate_draft(snap_body, draft)
    now = int(clock())

    # Phase 3: short write transaction re-verifying active generation before persisting.
    with db.transaction() as conn:
        still_valid = conn.execute(
            """
            SELECT 1
            FROM page_targets t
            JOIN resources r ON r.id = t.resource_id AND r.url = t.url
            WHERE t.id = ? AND t.resource_id = ? AND t.url = ? AND t.snapshot_id = ?
            """,
            (target_id, resource_id, expected_url, snapshot_id),
        ).fetchone()
        if still_valid is None:
            return CardGenerationOutcome(card=None, from_cache=False, stale_discarded=True)

        conn.execute(
            """
            INSERT INTO knowledge_cards
                (snapshot_id, method, version, summary, tags, evidence, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_id, method, version) DO UPDATE SET
                summary = excluded.summary,
                tags = excluded.tags,
                evidence = excluded.evidence,
                created_at = excluded.created_at
            """,
            (
                snapshot_id,
                method,
                version,
                summary,
                json.dumps(list(tags), ensure_ascii=False),
                json.dumps(list(evidence), ensure_ascii=False),
                now,
            ),
        )
        card = _load_active_card(
            conn,
            resource_id=resource_id,
            snapshot_id=snapshot_id,
            method=method,
            version=version,
        )
        assert card is not None
        return CardGenerationOutcome(card=card, from_cache=False, stale_discarded=False)
