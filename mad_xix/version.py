"""What build is running (``BUILD``) and what a browser loads (``CLIENT``), computed once.

``BUILD`` is a human label like ``3f2a9c1 2026-12-26 01:46Z``: the one line in ``mad_xix/BUILD``
(written by ``infra`` ``stage_bundle()`` for the deployed bundle), else the git short sha of the
checkout (``-dirty`` when it has changes) plus ``dev``, else just ``dev``.

``CLIENT`` is a 12-hex fingerprint of every page shell and static file a browser loads (not the
deploy-local ``static/audio`` and ``static/art``). A page compares the one it loaded with the one
the server reports and offers a refresh when they differ.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
BUILD_FILE = PACKAGE_DIR / "BUILD"
WEB_DIR = PACKAGE_DIR / "web"
SKIP_DIRS = ("static/audio", "static/art")


def read_build(build_file: Path = BUILD_FILE, repo: Path = PACKAGE_DIR.parent) -> str:
    try:
        line = build_file.read_text(encoding="utf-8").strip().splitlines()
        if line and line[0].strip():
            return line[0].strip()
    except OSError:
        pass
    try:

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", *args], cwd=repo, capture_output=True, text=True, timeout=5, check=True
            ).stdout.strip()

        sha = git("rev-parse", "--short", "HEAD")
        if not sha:
            return "dev"
        dirty = "-dirty" if git("status", "--porcelain") else ""
        return f"{sha}{dirty} dev"
    except Exception:
        return "dev"


def client_fingerprint(web_dir: Path = WEB_DIR) -> str:
    h = hashlib.sha256()
    for sub in ("pages", "static"):
        root = web_dir / sub
        if not root.is_dir():
            continue
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            rel = path.relative_to(web_dir).as_posix()
            if any(rel == d or rel.startswith(d + "/") for d in SKIP_DIRS):
                continue
            h.update(rel.encode())
            h.update(b"\0")
            h.update(path.read_bytes())
            h.update(b"\0")
    return h.hexdigest()[:12]


BUILD = read_build()
CLIENT = client_fingerprint()
