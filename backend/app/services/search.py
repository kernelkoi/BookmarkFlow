"""Keyword search over resource titles and addresses (design section 5.5).

Every word of a query must occur in the title or in the address. Filtering,
counting and ranking all happen in SQL, so a library of any size costs one pass
over it and only one page of rows reaches Python.
"""

import sqlite3

from app.db import Database
from app.services.library.resources import ResourceRow, match_terms, resource_rows
from app.services.library.types import LIKE_ESCAPE, Page, clamp_page, like_contains, split_terms

# ``title_hits`` counts the query words that occur in the title; the WHERE part is appended.
_SELECT = """
SELECT r.id, r.url, r.title, r.created_at,
       EXISTS (SELECT 1 FROM ws_items w WHERE w.resource_id = r.id) AS in_workspace,
       ({title_hits}) AS title_hits
FROM resources r
"""
# A match in the title beats one in the address only; between those, the shorter title
# and then the lower id come first. Without query words the newest resource is first.
_RANKED = "title_hits DESC, LENGTH(r.title), r.id"
_NEWEST = "r.created_at DESC, r.id DESC"


def search_resources(db: Database, q: str, limit: int = 20, offset: int = 0) -> Page[ResourceRow]:
    """A page of the resources whose title or address contains every word of ``q``.

    A word that only the address contains ranks below one the title contains.
    ``q`` without words lists the newest resources first.
    """
    conn = db.connect()
    try:
        return search_resource_page(conn, q, [], [], limit, offset)
    finally:
        conn.close()


def search_resource_page(
    conn: sqlite3.Connection,
    q: str,
    clauses: list[str],
    params: list[object],
    limit: int,
    offset: int,
) -> Page[ResourceRow]:
    """``search_resources`` over the resources that match ``clauses`` (``FROM resources r``)."""
    limit, offset = clamp_page(limit, offset)
    terms = split_terms(q)
    term_clauses, term_params = match_terms(terms)
    where = [*clauses, *term_clauses]
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""
    # One LIKE per word counts the words in the title; it is evaluated before the WHERE part.
    hits = " + ".join(f"(r.title LIKE ? ESCAPE '{LIKE_ESCAPE}')" for _ in terms) or "0"
    args = [*[like_contains(term) for term in terms], *params, *term_params, limit, offset]
    total = conn.execute(f"SELECT COUNT(*) FROM resources r{where_sql}", [*params, *term_params])
    rows = conn.execute(
        f"{_SELECT.format(title_hits=hits)}{where_sql} "
        f"ORDER BY {_RANKED if terms else _NEWEST} LIMIT ? OFFSET ?",
        args,
    ).fetchall()
    count = total.fetchone()[0]
    return Page(items=resource_rows(conn, rows), total=count, limit=limit, offset=offset)
