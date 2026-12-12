"""D11: content extraction + FTS5 search end-to-end test.

Run: python tests/test_content.py  (backend must be running on 127.0.0.1:8000)
"""

import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8000/api"


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def get(path: str) -> list:
    return json.loads(urllib.request.urlopen(BASE + path, timeout=10).read())


def main() -> int:
    print("[extract] https://example.com ...")
    r = post("/extract", {"url": "https://example.com", "save": True})
    print("  ok:", r["ok"], "| title:", repr(r["title"]), "| words:", r["word_count"],
          "| error:", r["error"])
    assert r["ok"], f"extraction failed: {r['error']}"
    assert r["word_count"] > 0

    print("[search] 'domain' via FTS ...")
    hits = get("/search?q=domain")
    titles = [h["title"] for h in hits]
    print("  hits:", hits[:2])
    assert any("example" in h["url"] for h in hits), "FTS should find example.com"

    print("[search] 'Welecome' fallback (no index yet case) ...")
    hits = get("/search?q=Example")
    print("  hits:", len(hits))

    print("CONTENT E2E: ALL CHECKS DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())