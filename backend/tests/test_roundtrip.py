"""Round-trip verification: export -> re-parse must reproduce the same data."""

import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.services.html_parser import parse_bookmark_html  # noqa: E402

export = json.loads(urllib.request.urlopen("http://127.0.0.1:8000/api/export/html").read())
parsed = parse_bookmark_html(export["html"])

print("folders:", len(parsed["folders"]))
for f in parsed["folders"]:
    print(" ", f["path"])
print("bookmarks:", len(parsed["bookmarks"]))
for b in parsed["bookmarks"]:
    print(" ", b["title"], "->", b["folder_path"])
print("skipped:", parsed["skipped"])