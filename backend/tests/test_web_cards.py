"""Tests for knowledge cards: offline excerpt, model authorization, evidence verification, cache."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.db import Database
from app.errors import ApiError
from app.services.web.cards import (
    OFFLINE_METHOD,
    CardError,
    ModelCardDraft,
    ModelInput,
    generate_knowledge_card,
    list_resource_cards,
)
from app.services.web.fetcher import RawResponse, SafeFetcher
from app.services.web.pages import fetch_resource_page
from app.settings import Settings

URL = "https://example.com/guide"
PUBLIC_IP = "93.184.216.34"
HTML = (
    b"<title>SQLite WAL Guide</title><main>"
    b"<p>Write-Ahead Logging improves concurrency for local SQLite databases.</p>"
    b"<p>Readers do not block writers and writers do not block readers.</p>"
    b"</main>"
)


def _seed_fetched_resource(tmp_path: Path) -> tuple[Database, int]:
    settings = Settings(data_dir=tmp_path / "v4", insights_enabled=True)
    db = Database(settings.data_dir / "bookmarkflow.db", settings)
    db.init_schema()
    with db.transaction() as conn:
        now = "2026-12-16T00:00:00Z"
        res_id = int(
            conn.execute(
                "INSERT INTO resources (url, url_norm, title, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (URL, URL, "SQLite WAL", now, now),
            ).lastrowid
        )
    fetcher = SafeFetcher(
        allowed_urls=[URL],
        resolver=lambda _h, _p: [PUBLIC_IP],
        transport=lambda _r: RawResponse(200, {"Content-Type": "text/html"}, HTML),
    )
    fetch_resource_page(db, res_id, fetcher)
    return db, res_id


def test_offline_excerpt_is_explicit_verified_and_cached(tmp_path: Path) -> None:
    db, res_id = _seed_fetched_resource(tmp_path)

    first = generate_knowledge_card(db, res_id, now_fn=lambda: 1_700_000_000)
    assert not first.from_cache and not first.stale_discarded
    assert first.card is not None
    assert first.card.is_offline_excerpt is True
    assert first.card.method == OFFLINE_METHOD
    assert first.card.summary.startswith("[离线摘录]")
    assert len(first.card.evidence) >= 1

    # Second call hits cache for the same (snapshot_id, method, version).
    second = generate_knowledge_card(db, res_id, now_fn=lambda: 1_700_000_500)
    assert second.from_cache
    assert second.card is not None and second.card.id == first.card.id


def test_model_adapter_requires_explicit_authorization(tmp_path: Path) -> None:
    db, res_id = _seed_fetched_resource(tmp_path)
    called = False

    def adapter(_inp: ModelInput) -> ModelCardDraft:
        nonlocal called
        called = True
        return ModelCardDraft(
            summary="WAL summary",
            tags=("sqlite",),
            evidence=("Write-Ahead Logging improves concurrency for local SQLite databases.",),
        )

    with pytest.raises(ApiError) as exc:
        generate_knowledge_card(db, res_id, use_model=True, model_authorized=False, adapter=adapter)
    assert exc.value.code == "model_not_authorized"
    assert not called


def test_authorized_model_receives_only_body_verifies_evidence_and_caches(tmp_path: Path) -> None:
    db, res_id = _seed_fetched_resource(tmp_path)
    seen_inputs: list[ModelInput] = []

    def adapter(inp: ModelInput) -> ModelCardDraft:
        seen_inputs.append(inp)
        return ModelCardDraft(
            summary="SQLite WAL allows concurrent reads and writes.",
            tags=("SQLite", "WAL", "sqlite"),
            evidence=("Readers do not block writers and writers do not block readers.",),
        )

    first = generate_knowledge_card(
        db,
        res_id,
        use_model=True,
        model_authorized=True,
        model_version="local-qwen-v1",
        adapter=adapter,
        now_fn=lambda: 1_700_000_000,
    )
    assert not first.from_cache
    assert first.card is not None
    assert not first.card.is_offline_excerpt
    assert first.card.tags == ("SQLite", "WAL")
    assert len(seen_inputs) == 1
    assert seen_inputs[0].title == "SQLite WAL Guide"
    assert "Write-Ahead Logging" in seen_inputs[0].body

    # Cached on second call: adapter is NOT invoked again.
    second = generate_knowledge_card(
        db,
        res_id,
        use_model=True,
        model_authorized=True,
        model_version="local-qwen-v1",
        adapter=adapter,
    )
    assert second.from_cache
    assert len(seen_inputs) == 1


def test_fabricated_evidence_is_rejected_without_persisting(tmp_path: Path) -> None:
    db, res_id = _seed_fetched_resource(tmp_path)

    def hallucinating_adapter(_inp: ModelInput) -> ModelCardDraft:
        return ModelCardDraft(
            summary="Fabricated claim",
            tags=("fake",),
            evidence=("This quote does not exist anywhere in the page body.",),
        )

    with pytest.raises(CardError) as exc:
        generate_knowledge_card(
            db,
            res_id,
            use_model=True,
            model_authorized=True,
            adapter=hallucinating_adapter,
        )
    assert exc.value.code == "fabricated_evidence"
    assert list_resource_cards(db, res_id) == []

    # Bare string evidence must be rejected (cannot bypass via single-char iteration).
    def bare_str_adapter(_inp: ModelInput) -> ModelCardDraft:
        return ModelCardDraft(
            summary="Bad shape",
            tags=("ok",),
            evidence="WAL",  # type: ignore[arg-type]
        )

    with pytest.raises(CardError) as exc_bare:
        generate_knowledge_card(
            db, res_id, use_model=True, model_authorized=True, adapter=bare_str_adapter
        )
    assert exc_bare.value.code == "invalid_evidence"
    assert list_resource_cards(db, res_id) == []


def test_midflight_url_change_discards_late_card_and_hides_orphaned_cards(tmp_path: Path) -> None:
    db, res_id = _seed_fetched_resource(tmp_path)
    # Create one valid offline card first.
    generate_knowledge_card(db, res_id)
    assert len(list_resource_cards(db, res_id)) == 1

    def mutating_adapter(_inp: ModelInput) -> ModelCardDraft:
        with db.transaction() as conn:
            conn.execute(
                "UPDATE resources SET url = ?, url_norm = ? WHERE id = ?",
                ("https://example.com/moved", "https://example.com/moved", res_id),
            )
        return ModelCardDraft(
            summary="Late summary",
            tags=("late",),
            evidence=("Write-Ahead Logging improves concurrency for local SQLite databases.",),
        )

    outcome = generate_knowledge_card(
        db,
        res_id,
        use_model=True,
        model_authorized=True,
        adapter=mutating_adapter,
    )
    assert outcome.stale_discarded
    assert outcome.card is None
    # Detached generation's previous card is also hidden from active queries.
    assert list_resource_cards(db, res_id) == []
