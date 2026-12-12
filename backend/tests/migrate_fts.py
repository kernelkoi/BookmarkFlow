"""One-off: drop the old external-content FTS table and recreate it (D11)."""

import sqlite3

conn = sqlite3.connect("data/bookmarkflow.db")
conn.execute("DROP TABLE IF EXISTS bookmarks_fts")
conn.execute(
    "CREATE VIRTUAL TABLE bookmarks_fts USING fts5(title, url, content, tokenize='unicode61')"
)
conn.commit()
print("bookmarks_fts recreated")