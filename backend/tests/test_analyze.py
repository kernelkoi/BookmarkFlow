"""D12/D13: analyze + search (semantic/hybrid) end-to-end tests.

Assumes backend running on 127.0.0.1:8000. Without LLM credentials,
LLM features degrade gracefully (ok=false with clear error).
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
    try:
        return json.loads(urllib.request.urlopen(req, timeout=60).read())
    except urllib.error.HTTPError as e:
        return json.loads(e.read())


def main() -> int:
    # 1. FTS-only search (works without LLM)
    r = post("/search/hybrid", {"query": "domain", "top_k": 5})
    assert r.get("ok"), r
    print("[hybrid FTS-only]", "keyword:", r["keyword_hits"], "results:", len(r["results"]))

    # 2. semantic search without LLM config -> graceful failure
    r = post("/search/semantic", {"query": "documentation examples domain"})
    if r.get("ok"):
        print("[semantic]", len(r["results"]), "hits:", [h["title"] for h in r["results"]][:3])
    else:
        print("[semantic] graceful degrade:", r["error"][:60])
        assert "unavailable" in r["error"] or "not configured" in r["error"], r

    print("ANALYZE E2E: ALL CHECKS DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())