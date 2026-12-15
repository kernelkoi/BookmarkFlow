"""Release-only integrated smoke test, invoked with the freshly built Vite output."""

import os
import re
from pathlib import Path

from app_helpers import running_client


def test_release_serves_the_build_and_round_trips_a_bookmark(tmp_path: Path) -> None:
    dist = Path(os.environ["BOOKMARKFLOW_RELEASE_DIST"])
    address = "https://example.com/bookmarkflow-quality"
    title = "BookmarkFlow Release Smoke"
    html = (
        '<!DOCTYPE NETSCAPE-Bookmark-file-1><META HTTP-EQUIV="Content-Type" '
        'CONTENT="text/html; charset=UTF-8"><TITLE>Bookmarks</TITLE><DL><p>'
        f'<DT><A HREF="{address}">{title}</A></DL><p>'
    ).encode()

    with running_client(tmp_path, static_dir=dist) as client:
        client.get("/api/health").raise_for_status()
        page = client.get("/").raise_for_status()
        assets = re.findall(r'(?:src|href)="(/assets/[^"?#]+)"', page.text)
        assert {Path(asset).suffix for asset in assets} >= {".js", ".css"}
        for asset in assets:
            response = client.get(asset).raise_for_status()
            assert response.content == (dist / asset.removeprefix("/")).read_bytes()
            assert "text/html" not in response.headers["content-type"]

        url = "/api/sources/import-html"
        first = client.post(url, files={"files": ("release.html", html, "text/html")})
        source_id = first.raise_for_status().json()["reports"][0]["source_id"]
        page = client.get("/api/resources", params={"source_id": source_id}).raise_for_status()
        [resource] = page.json()["items"]
        assert (resource["title"], resource["url"]) == (title, address)
        client.post("/api/workspace/items", json={"resource_id": resource["id"]}).raise_for_status()
        download = client.post("/api/export/html", json={"scope": "workspace"}).raise_for_status()
        assert download.headers["content-disposition"].startswith("attachment;")
        second = client.post(url, files={"files": ("reimport.html", download.content, "text/html")})
        new_source = second.raise_for_status().json()["reports"][0]["source_id"]
        assert new_source != source_id
        contents = client.get("/api/resources", params={"source_id": new_source}).raise_for_status()
        assert [(r["id"], r["title"], r["url"]) for r in contents.json()["items"]] == [
            (resource["id"], title, address)
        ]
