"""Persistent UI-configurable allowlist of public HTTPS URLs for controlled fetching."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from app.db import INSIGHTS_SCHEMA_VERSION, Database
from app.errors import ApiError
from app.services.web.content import ContentError, normalize_public_https_url


@dataclass(frozen=True, slots=True)
class AllowlistEntryView:
    id: int | None
    url: str
    label: str
    enabled: bool
    source: str  # "database" | "env"
    created_at: int | None


def _require_v4(db: Database) -> None:
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        raise ApiError(409, "insights_disabled", "当前未启用隔离模式（第 4 版库）")


def _normalize_or_raise(raw_url: str) -> str:
    try:
        normalized = normalize_public_https_url(raw_url, check_length=True)
    except ContentError as exc:
        raise ApiError(400, exc.code, exc.message) from None
    if normalized is None:
        raise ApiError(
            400,
            "invalid_url",
            "仅支持标准 443 端口、无凭据与查询参数的公开 HTTPS 地址",
        )
    return normalized


def active_db_allowlist(db: Database) -> frozenset[str]:
    """Return normalized public HTTPS URLs currently enabled in ``fetch_allowlist``."""
    if db.schema_version != INSIGHTS_SCHEMA_VERSION:
        return frozenset()
    if not db.path.is_file():
        return frozenset()
    try:
        with db.read_snapshot() as conn:
            rows = conn.execute(
                "SELECT url_norm FROM fetch_allowlist WHERE enabled = 1"
            ).fetchall()
    except Exception:
        return frozenset()
    valid: set[str] = set()
    for row in rows:
        try:
            normalized = normalize_public_https_url(str(row["url_norm"]), check_length=True)
        except ContentError:
            normalized = None
        if normalized is not None:
            valid.add(normalized)
    return frozenset(valid)


def list_allowlist(db: Database) -> list[AllowlistEntryView]:
    """List database-managed allowlist entries plus read-only env entries."""
    _require_v4(db)
    entries: list[AllowlistEntryView] = []
    seen_db: set[str] = set()
    with db.read_snapshot() as conn:
        rows = conn.execute(
            """
            SELECT id, url_norm, label, enabled, created_at
            FROM fetch_allowlist
            ORDER BY id DESC
            """
        ).fetchall()
        for row in rows:
            url_norm = str(row["url_norm"])
            seen_db.add(url_norm)
            entries.append(
                AllowlistEntryView(
                    id=int(row["id"]),
                    url=url_norm,
                    label=str(row["label"]),
                    enabled=bool(row["enabled"]),
                    source="database",
                    created_at=int(row["created_at"]),
                )
            )
    for raw in db.settings.allowed_fetch_urls:
        try:
            norm = normalize_public_https_url(raw, check_length=True)
        except ContentError:
            norm = None
        if norm and norm not in seen_db:
            seen_db.add(norm)
            entries.append(
                AllowlistEntryView(
                    id=None,
                    url=norm,
                    label="环境变量配置",
                    enabled=True,
                    source="env",
                    created_at=None,
                )
            )
    return entries


def upsert_allowlist_url(
    db: Database,
    raw_url: str,
    *,
    label: str = "",
    enabled: bool = True,
    now_fn: Callable[[], int] | None = None,
) -> AllowlistEntryView:
    """Authorize (or re-enable / relabel) a public HTTPS URL in the database allowlist."""
    _require_v4(db)
    normalized = _normalize_or_raise(raw_url)
    clean_label = label.strip()[:120]
    clock = now_fn or (lambda: int(time.time()))
    now = int(clock())

    with db.transaction() as conn:
        existing = conn.execute(
            "SELECT id, label, created_at FROM fetch_allowlist WHERE url_norm = ?",
            (normalized,),
        ).fetchone()
        if existing is None:
            cur = conn.execute(
                """
                INSERT INTO fetch_allowlist (url_norm, label, enabled, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (normalized, clean_label, 1 if enabled else 0, now),
            )
            entry_id = int(cur.lastrowid)
            created_at = now
            final_label = clean_label
        else:
            entry_id = int(existing["id"])
            created_at = int(existing["created_at"])
            final_label = clean_label if clean_label else str(existing["label"])
            conn.execute(
                "UPDATE fetch_allowlist SET label = ?, enabled = ? WHERE id = ?",
                (final_label, 1 if enabled else 0, entry_id),
            )
    return AllowlistEntryView(
        id=entry_id,
        url=normalized,
        label=final_label,
        enabled=bool(enabled),
        source="database",
        created_at=created_at,
    )


def set_allowlist_enabled(db: Database, entry_id: int, *, enabled: bool) -> AllowlistEntryView:
    """Enable or disable a database-managed allowlist entry."""
    _require_v4(db)
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT id, url_norm, label, created_at FROM fetch_allowlist WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise ApiError(404, "allowlist_not_found", f"授权网址记录 {entry_id} 不存在")
        conn.execute(
            "UPDATE fetch_allowlist SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, entry_id),
        )
        return AllowlistEntryView(
            id=int(row["id"]),
            url=str(row["url_norm"]),
            label=str(row["label"]),
            enabled=bool(enabled),
            source="database",
            created_at=int(row["created_at"]),
        )


def delete_allowlist_entry(db: Database, entry_id: int) -> None:
    """Remove a database-managed allowlist entry."""
    _require_v4(db)
    with db.transaction() as conn:
        cur = conn.execute("DELETE FROM fetch_allowlist WHERE id = ?", (entry_id,))
        if cur.rowcount == 0:
            raise ApiError(404, "allowlist_not_found", f"授权网址记录 {entry_id} 不存在")
