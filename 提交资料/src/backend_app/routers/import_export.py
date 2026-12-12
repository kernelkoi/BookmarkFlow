"""HTML bookmark import/export endpoints (D2: real parsing and export)."""

from fastapi import APIRouter, File, HTTPException, UploadFile

from ..db import get_db
from ..services.html_parser import parse_bookmark_html

router = APIRouter(prefix="/api", tags=["import-export"])


def _resolve_folder(conn, path: str):
    """Return the folder id for an absolute path, creating it if needed."""
    if not path:
        return None
    row = conn.execute(
        "SELECT id FROM folders WHERE path = ?", (path,)
    ).fetchone()
    if row is not None:
        return row["id"]
    parts = path.split("/")
    parent_path = "/".join(parts[:-1])
    parent_id = _resolve_folder(conn, parent_path)
    cur = conn.execute(
        """INSERT INTO folders (name, parent_id, path, origin)
           VALUES (?, ?, ?, 'html')""",
        (parts[-1], parent_id, path),
    )
    return cur.lastrowid


@router.post("/import/html-upload")
async def import_html_upload(file: UploadFile = File(...)) -> dict:
    """Upload an HTML bookmark file; parse and store in a transaction."""
    if not file.filename or not file.filename.lower().endswith(".html"):
        raise HTTPException(status_code=400, detail="Only .html files are accepted")
    content = (await file.read()).decode("utf-8", errors="replace")
    try:
        result = parse_bookmark_html(content)
    except NotImplementedError:
        raise HTTPException(status_code=501, detail="Parsing not implemented yet (D2)")

    folders_created = 0
    bookmarks_created = 0
    skipped = result.get("skipped", 0)
    conn = get_db()
    try:
        conn.execute("BEGIN")
        for f in result.get("folders", []):
            row = conn.execute(
                "SELECT id FROM folders WHERE path = ?", (f["path"],)
            ).fetchone()
            if row is None:
                _resolve_folder(conn, f["path"])
                folders_created += 1
        path_to_id = {
            f["path"]: conn.execute(
                "SELECT id FROM folders WHERE path = ?", (f["path"],)
            ).fetchone()["id"]
            for f in result.get("folders", [])
        }
        for b in result.get("bookmarks", []):
            existing = conn.execute(
                "SELECT id FROM bookmarks WHERE url = ?", (b["url"],)
            ).fetchone()
            if existing is not None:
                skipped += 1
                continue
            folder_id = path_to_id.get(b.get("folder_path") or "")
            conn.execute(
                """INSERT INTO bookmarks (url, title, folder_id, origin, tags)
                   VALUES (?, ?, ?, 'html', '')""",
                (b["url"], b["title"], folder_id),
            )
            bookmarks_created += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"folders_created": folders_created, "bookmarks_created": bookmarks_created, "skipped": skipped}


@router.get("/export/html")
def export_html_endpoint() -> dict:
    """Export all bookmarks as a Netscape-format HTML file (real D2 export)."""
    conn = get_db()
    try:
        folders = [dict(r) for r in conn.execute("SELECT * FROM folders").fetchall()]
        bookmarks = [dict(r) for r in conn.execute("SELECT * FROM bookmarks").fetchall()]
    finally:
        conn.close()
    folder_id_to_path = {f["id"]: f["path"] for f in folders}
    enriched = []
    for b in bookmarks:
        path = folder_id_to_path.get(b.get("folder_id") or 0, "")
        enriched.append({**b, "folder_path": path})

    from ..services.html_exporter import export_html
    return {"filename": "bookmarkflow_export.html", "html": export_html(enriched, folders)}