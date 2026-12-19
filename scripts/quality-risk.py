"""Advisory path-based review triage; never declares independent review complete."""

import argparse
import json
import os
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
R3_PATHS = (
    "backend/app/db.py",
    "backend/app/settings.py",
    "backend/app/main.py",
    "backend/app/__main__.py",
    "backend/app/services/backup.py",
    "backend/app/api/insights.py",
    "backend/app/services/web/monitors.py",
    "backend/app/services/web/allowlist.py",
    "frontend/src/components/allowlistdialog.vue",
    "backend/app/services/web/extractors.py",
    "frontend/src/components/monitorformdialog.vue",
    "backend/app/services/audit.py",
    "backend/app/services/library/chrome_reader.py",
    "backend/app/services/library/resources.py",
    "backend/app/services/library/sources.py",
    "backend/app/services/library/workspace.py",
    "*/migrations/*",
    "*/services/*auth*",
    "*/services/*fetch*",
    "*/services/*browser*",
    "backend/pyproject.toml",
    "backend/uv.lock",
    "frontend/package.json",
    "frontend/package-lock.json",
    "scripts/start.ps1",
    "scripts/dev.ps1",
    ".github/workflows/*",
)
R1_PATHS = ("backend/tests/*", "frontend/src/styles/*", "frontend/src/components/*")


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def changed_paths(base_ref: str | None) -> set[str]:
    raw = [
        git("diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD", "--"),
        git("diff", "--no-renames", "--name-only", "-z", "--"),
        git("ls-files", "--others", "--exclude-standard", "-z"),
    ]
    if base_ref is not None:
        commit = git("rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
        base = git("merge-base", commit.decode("ascii").strip(), "HEAD")
        raw.append(
            git("diff", "--no-renames", "--name-only", "-z", base.decode().strip(), "HEAD", "--")
        )
    return {os.fsdecode(path) for paths in raw for path in paths.split(b"\0") if path}


def level(path: str) -> int:
    path = path.casefold()
    if any(fnmatchcase(path, pattern) for pattern in R3_PATHS):
        return 3
    if path.startswith("docs/") or path in ("readme.md", "agents.md", "claude.md"):
        return 0
    if any(fnmatchcase(path, pattern) for pattern in R1_PATHS):
        return 1
    return 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", help="also include commits since the merge base with HEAD")
    args = parser.parse_args()
    try:
        paths = changed_paths(args.base_ref)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Cannot determine changed paths: {exc}", file=sys.stderr)
        return 2
    highest = 0
    for path in sorted(paths):
        risk = level(path)
        highest = max(highest, risk)
        print(f"R{risk} candidate {json.dumps(path)}")
    if not paths:
        print("No changed paths in the inspected scope.")
    print("Paths only: assess behavior, data, and cross-module contracts before editing.")
    if highest == 3:
        print("R3 candidate: stop for high-capability design/review, targeted tests and rollback.")
        return 3
    if highest == 2:
        print("R2 candidate: write an implementation contract and run relevant regressions.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
