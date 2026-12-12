"""D16-D19: link health + keyword monitoring E2E tests.

Run: python tests/test_health.py  (backend must be running on 127.0.0.1:8000)
"""

import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8000/api"


def post(path: str, payload: dict | None = None) -> dict | list:
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=120).read())


def get(path: str):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=10).read())


def main() -> int:
    # find a real bookmark to test against
    bookmarks = get("/bookmarks")
    assert bookmarks, "no bookmarks in DB"
    target = bookmarks[0]
    bid = target["id"]
    print(f"[health] checking bookmark {bid}: {target['url']}")

    r = post("/health/check", {"bookmark_id": bid})
    print("  ->", r)
    assert r["status"] in ("ok", "redirect", "transient", "login_required",
                           "blocked", "dead"), r

    r = post("/health/check-all")
    print(f"[health check-all] checked {r['checked']} bookmarks")
    assert r["checked"] >= 1

    overview = get("/health")
    print(f"[health overview] total={overview['total_bookmarks']}", overview["summary"])

    r = post("/monitors", {"bookmark_id": bid, "keyword": "example"})
    mid = r["monitor_id"]
    print(f"[monitor] created id={mid} keyword='example'")

    r = post("/monitors/run-all")
    print(f"[monitor run-all] ran {r['ran']}: {r['results'][0] if r['results'] else 'none'}")

    monitors = get("/monitors")
    assert any(m["id"] == mid for m in monitors), "monitor should be listed"

    logs = get(f"/monitors/{mid}/logs")
    assert logs, "monitor should have at least one log"
    print(f"[monitor logs] {[(l['status'], l['detail'][:40]) for l in logs[:2]]}")

    print("HEALTH E2E: ALL CHECKS DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())