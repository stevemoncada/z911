"""App version stamp (Z91-1066): BUILD label, CLIENT fingerprint, and where they are exposed."""

from __future__ import annotations

import html
import json
import re
import subprocess
from pathlib import Path

import httpx
from websockets.asyncio.client import connect

from mad_xix import version
from tests.test_server import Msg, game_server, run


def test_build_file_wins(tmp_path: Path) -> None:
    f = tmp_path / "BUILD"
    f.write_text("abc1234 2026-12-26 01:46Z\nignored\n")
    assert version.read_build(f, tmp_path) == "abc1234 2026-12-26 01:46Z"


def test_build_falls_back_to_dev_without_git(tmp_path: Path) -> None:
    assert version.read_build(tmp_path / "missing", tmp_path) == "dev"


def test_build_from_git(tmp_path: Path) -> None:
    def git(*a: str) -> None:
        subprocess.run(
            ["git", "-c", "user.email=a@b", "-c", "user.name=t", *a], cwd=tmp_path, check=True
        )

    git("init", "-q")
    (tmp_path / "x").write_text("1")
    git("add", "x")
    git("commit", "-q", "-m", "x")
    assert re.fullmatch(r"[0-9a-f]+ dev", version.read_build(tmp_path / "none", tmp_path))
    (tmp_path / "x").write_text("2")
    assert re.fullmatch(r"[0-9a-f]+-dirty dev", version.read_build(tmp_path / "none", tmp_path))


def test_client_fingerprint_follows_served_files(tmp_path: Path) -> None:
    (tmp_path / "pages").mkdir()
    (tmp_path / "static" / "audio").mkdir(parents=True)
    (tmp_path / "static" / "art").mkdir()
    (tmp_path / "pages" / "a.html").write_text("page")
    (tmp_path / "static" / "app.js").write_text("one")
    first = version.client_fingerprint(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{12}", first)
    assert version.client_fingerprint(tmp_path) == first
    (tmp_path / "static" / "audio" / "buzz.m4a").write_text("local")
    (tmp_path / "static" / "art" / "x.png").write_text("local")
    assert version.client_fingerprint(tmp_path) == first  # deploy-local files don't count
    (tmp_path / "static" / "app.js").write_text("two")
    assert version.client_fingerprint(tmp_path) != first


async def _surfaces(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, httpx.AsyncClient(base_url=f"http://{addr}") as http:
        h = (await http.get("/mad-xix/healthz")).json()
        assert h["build"] == version.BUILD and h["client"] == version.CLIENT
        assert re.fullmatch(r"[0-9a-f]{12}", h["client"])
        pages = ("/mad-xix", "/mad-xix/board", "/mad-xix/host", "/mad-xix/play", "/mad-xix/solo")
        for path in pages:
            text = (await http.get(path)).text
            assert f'<meta name="madxix-client" content="{version.CLIENT}">' in text, path
            assert f'content="{html.escape(version.BUILD, quote=True)}"' in text, path
        chooser = (await http.get("/mad-xix")).text
        assert f"build {html.escape(version.BUILD)}" in chooser and "<!--build-->" not in chooser
        async with connect(f"ws://{addr}/ws") as ws:
            await ws.send(json.dumps({"type": "hello", "role": "board"}))
            welcome: Msg = json.loads(await ws.recv())
            assert welcome["type"] == "welcome"
            assert welcome["client"] == version.CLIENT and welcome["build"] == version.BUILD


def test_version_surfaces(tmp_path: Path) -> None:
    run(_surfaces, tmp_path)
