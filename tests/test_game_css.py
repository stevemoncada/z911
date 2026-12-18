"""The game stylesheet keeps today's look on browsers without color-mix() (Z91-1043).

Themed colours (color-mix(), `in srgb` gradient interpolation) must only appear inside an
``@supports`` block: an old browser (Safari < 16.2, Chrome < 111) drops a declaration it can't
parse, or worse, keeps a var() one that turns invalid at computed-value time (no background).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "mad_xix/web/src/game.css"
BUILT = ROOT / "mad_xix/web/static/game.css"


def _built_css(tmp_path: Path) -> str:
    """Build the CSS fresh when the Tailwind CLI + art.gen.css are present, else read the build."""
    tailwind = sorted((ROOT / "bin").glob("tailwindcss-*"))
    if tailwind and (SRC.parent / "art.gen.css").exists():
        out = tmp_path / "game.css"
        subprocess.run(
            [str(tailwind[-1]), "-i", str(SRC), "-o", str(out), "--minify"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            timeout=60,
        )
        return out.read_text()
    if BUILT.exists():
        return BUILT.read_text()
    pytest.skip("no Tailwind CLI and no built game.css (run make game-css)")


def _outside_supports(css: str) -> str:
    """The CSS with every ``@supports (...) {...}`` block removed (braces balanced)."""
    out: list[str] = []
    i = 0
    while True:
        j = css.find("@supports", i)
        if j < 0:
            out.append(css[i:])
            return "".join(out)
        out.append(css[i:j])
        k = css.index("{", j) + 1
        depth = 1
        while depth:
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
        i = k


def test_color_mix_and_interpolation_only_inside_supports(tmp_path: Path) -> None:
    css = _built_css(tmp_path)
    assert "@supports" in css
    base = _outside_supports(css)
    assert "color-mix(" not in base
    assert not re.search(r"gradient\([^;{}]*?\bin (srgb|oklab|oklch|lab|hsl)\b", base)
    # the theme hooks themselves only apply where color-mix() works
    assert "--theme-" not in base


def test_themed_rules_exist_for_modern_browsers(tmp_path: Path) -> None:
    css = _built_css(tmp_path)
    assert "var(--theme-board," in css
    assert "in srgb, var(--th-board-light)" in css
