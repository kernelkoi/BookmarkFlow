"""Opt-in Chrome checks. Run with pytest tests/ui_smoke.py and an installed Node Playwright."""

import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import uvicorn

from tests.app_helpers import build_test_app


def test_bookmark_ui(tmp_path: Path) -> None:
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    dist = tmp_path / "dist"
    node = shutil.which("node")
    assert node, "Node required"
    subprocess.run(
        [node, "node_modules/vite/bin/vite.js", "build", "--outDir", str(dist)],
        cwd=frontend,
        check=True,
        timeout=120,
    )
    profile = tmp_path / "browsers/Google/Chrome/User Data/Default/Bookmarks"
    profile.parent.mkdir(parents=True)
    fixture = (Path(__file__).parent / "fixtures/chrome_default.json").read_bytes()
    profile.write_bytes(fixture)
    app = build_test_app(tmp_path, static_dir=dist)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            subprocess.run(
                [node, "tests/ui-smoke.mjs"],
                cwd=frontend,
                env={**os.environ, "BOOKMARKFLOW_UI_TEST_ORIGIN": origin},
                check=True,
                timeout=120,
            )
            assert profile.read_bytes() == fixture
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()
