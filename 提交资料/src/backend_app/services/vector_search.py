"""Semantic vector search via sqlite-vec (D13)."""

import sqlite3
from pathlib import Path
from typing import Any

import sqlite_vec

from ..db import DB_PATH


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    sqlite_vec.load(conn)
    return conn


def _blob(vec: list[float]) -> bytes:
    """Pack float vector into little-endian bytes (sqlite-vec blob format)."""
    return b"".join(struct_pack(x) for x in vec)


def struct_pack(x: float) -> bytes:
    import struct

    return struct.pack("<f", x)


def upsert(bookmark_id: int, embedding: list[float]) -> None:
    conn = _connect()
    try:
        conn.execute("DELETE FROM bookmarks_vec WHERE bookmark_id = ?", (bookmark_id,))
        conn.execute(
            "INSERT INTO bookmarks_vec(bookmark_id, embedding) VALUES (?, ?)",
            (bookmark_id, _blob(embedding)),
        )
        conn.commit()
    finally:
        conn.close()


def search(query_vec: list[float], limit: int = 10) -> list[dict[str, Any]]:
    """KNN search over bookmark embeddings."""
    conn = _connect()
    try:
        rows = conn.execute(
            """SELECT v.bookmark_id, v.embedding <-> ? AS distance
               FROM bookmarks_vec v
               ORDER BY distance
               LIMIT ?""",
            (_blob(query_vec), limit),
        ).fetchall()
        return [{"bookmark_id": r[0], "distance": r[1]} for r in rows]
    finally:
        conn.close()