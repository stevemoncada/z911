"""Theme guard (Z91-1048): new colours must go through the game's colour theme (Z91-1043).

Two checks, both part of ``make check``:

1. **Stylesheet** (``mad_xix/web/src/game.css``, the source): every colour literal outside
   ``@theme``, ``:root``, ``@font-face`` and ``@supports`` blocks must be neutral (a grey,
   R == G == B, at any alpha: white, black, translucent overlays) or covered by a themed override:

   a. the rule itself holds a nested ``@supports (color: color-mix(in srgb, red, red)) { ... }``
      block that uses ``var(``, or
   b. the same selector (or ``@keyframes`` name) is re-declared with ``var(`` inside a top-level
      ``@supports`` block, or
   c. the rule (or an enclosing rule / ``@keyframes``) is marked ``/* theme: fixed — why */``,
      inside it or on the line just above it, for colours that are deliberately not themed.

   Inside ``@keyframes`` a non-neutral literal needs (b) or (c): themed keyframes should read a
   custom property (``var(--ring)``) that the animated rule sets and overrides in ``@supports``.

2. **Pages and scripts** (``mad_xix/web/pages/*.html``, ``mad_xix/web/static/*.js``): Tailwind
   palette colour classes (``bg-red-500``, ``hover:text-emerald-300/80``, ...) and quoted hex
   colours bypass the theme. Today's ones are recorded as counts per (file, token) in
   ``tests/theme_baseline.json``; a new (file, token) or a higher count fails, and so does a
   lower count (the baseline is stale: lower it, so it only ever tightens). Greys
   (slate/gray/zinc/neutral/stone), white, black and the project tokens (``jeopardy-*``,
   ``team-*``, ``control``) are fine.

   Rewrite the baseline on purpose with::

       uv run python -m tests.test_theme_guard --update-baseline
       # or: THEME_BASELINE_UPDATE=1 uv run pytest tests/test_theme_guard.py
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "mad_xix/web/src/game.css"
PAGES = ROOT / "mad_xix/web/pages"
STATIC = ROOT / "mad_xix/web/static"
BASELINE = ROOT / "tests/theme_baseline.json"

CSS_HINT = (
    "add a themed override inside @supports (color: color-mix(in srgb, red, red)) "
    "(see 'Color themes' in CLAUDE.md) or mark it /* theme: fixed — why */"
)
PAGE_HINT = (
    "use the theme tokens (jeopardy-*, team-*, control) or a themed class in game.css; "
    "if it's deliberate, update the baseline: uv run python -m tests.test_theme_guard "
    "--update-baseline"
)

# ---- stylesheet ---------------------------------------------------------------------------------

THEMED_SUPPORTS = "@supports (color: color-mix("
MARKER = re.compile(r"/\*\s*theme:\s*fixed\b")
HEX = re.compile(r"(?<![\w-])#([0-9a-fA-F]{3,8})(?![\w-])")
FUNC = re.compile(r"\b(rgba?|hsla?)\(([^()]*)\)", re.IGNORECASE)
NAMED = re.compile(
    r"(?<![\w-])(red|orange|yellow|gold|green|lime|blue|navy|purple|violet|magenta|fuchsia|"
    r"pink|cyan|aqua|teal|brown|maroon|olive|indigo|crimson|coral|tomato|salmon)(?![\w-])",
    re.IGNORECASE,
)
SKIPPED_BLOCKS = ("@theme", ":root", "@font-face", "@supports")


@dataclass
class Block:
    prelude: str  # selector / at-rule, whitespace collapsed
    line: int  # line of the prelude's first character
    start: int  # offset of "{"
    end: int = 0  # offset of the matching "}"
    own: list[tuple[int, str]] = field(default_factory=list)  # (line, declaration text)
    children: list[Block] = field(default_factory=list)
    parent: Block | None = None
    marked: bool = False

    def is_at(self, name: str) -> bool:
        return self.prelude.startswith(name)


def _blank_comments(css: str) -> tuple[str, list[int]]:
    """CSS with comments replaced by spaces (offsets and lines kept) + offsets of markers."""
    out = list(css)
    markers: list[int] = []
    for m in re.finditer(r'"[^"\n]*"|\'[^\'\n]*\'|/\*.*?\*/', css, re.DOTALL):
        if not m.group().startswith("/*"):
            continue  # a string ("../static/*.js" is not a comment)
        if MARKER.match(m.group()):
            markers.append(m.start())
        for i in range(m.start(), m.end()):
            if out[i] != "\n":
                out[i] = " "
    return "".join(out), markers


def parse_css(css: str) -> Block:
    """A tree of rule blocks (the root holds the top level). Strings are not special-cased:
    game.css has no braces or semicolons inside strings."""
    clean, markers = _blank_comments(css)
    line_at = [0] * (len(clean) + 1)
    n = 1
    for i, ch in enumerate(clean):
        line_at[i] = n
        if ch == "\n":
            n += 1
    line_at[len(clean)] = n

    root = Block("", 0, -1)
    stack = [root]
    seg = 0  # start of the current prelude / declaration
    for i, ch in enumerate(clean):
        if ch == "{":
            text = clean[seg:i]
            lead = len(text) - len(text.lstrip())
            blk = Block(" ".join(text.split()), line_at[seg + lead], i, parent=stack[-1])
            stack[-1].children.append(blk)
            stack.append(blk)
            seg = i + 1
        elif ch in ";}":
            text = clean[seg:i]
            if text.strip():
                lead = len(text) - len(text.lstrip())
                stack[-1].own.append((line_at[seg + lead], " ".join(text.split())))
            if ch == "}":
                stack.pop().end = i
            seg = i + 1

    # A marker marks the innermost block whose body holds it, or a block whose prelude starts
    # on the marker's line or the line after it.
    def visit(b: Block) -> None:
        for c in b.children:
            for m in markers:
                inside = c.start < m < c.end and not any(g.start < m < g.end for g in c.children)
                if inside or line_at[m] in (c.line, c.line - 1):
                    c.marked = True
            visit(c)

    visit(root)
    return root


def _channels(func: str, args: str) -> tuple[float, float, float] | None:
    nums = re.findall(r"-?[\d.]+%?", args.split("/")[0])
    if len(nums) < 3:
        return None
    try:
        a, b, c = (float(x.rstrip("%")) for x in nums[:3])
    except ValueError:
        return None
    if func.lower().startswith("hsl"):  # hue, saturation, lightness: grey when unsaturated
        return (0, 0, 0) if b == 0 or c in (0, 100) else (a, b, c + 1000)
    return a, b, c


def _is_neutral_hex(h: str) -> bool:
    if len(h) in (3, 4):
        return h[0].lower() == h[1].lower() == h[2].lower()
    return h[0:2].lower() == h[2:4].lower() == h[4:6].lower()


def colour_literals(decl: str) -> list[str]:
    """The non-neutral colour literals in one declaration."""
    found: list[str] = []
    for m in HEX.finditer(decl):
        if len(m.group(1)) in (3, 4, 6, 8) and not _is_neutral_hex(m.group(1)):
            found.append(m.group())
    for m in FUNC.finditer(decl):
        ch = _channels(m.group(1), m.group(2))
        if ch is not None and not (ch[0] == ch[1] == ch[2]):
            found.append(m.group())
    value = decl.split(":", 1)[1] if ":" in decl else ""
    if not value.lstrip().startswith(("var(", '"')) and "font" not in decl.split(":", 1)[0]:
        found += [m.group() for m in NAMED.finditer(value)]
    return found


def _themed(b: Block) -> bool:
    """b holds a nested themed @supports block that uses var()."""

    def uses_var(x: Block) -> bool:
        return any("var(" in d for _, d in x.own) or any(uses_var(c) for c in x.children)

    return any(c.is_at("@supports") and uses_var(c) for c in b.children)


def _top_level_overrides(root: Block) -> set[str]:
    """Preludes re-declared with var() inside top-level themed @supports blocks."""
    out: set[str] = set()

    def walk(b: Block) -> None:
        for c in b.children:
            if any("var(" in d for _, d in c.own) or (
                c.is_at("@keyframes") and any("var(" in d for f in c.children for _, d in f.own)
            ):
                out.add(c.prelude)
            walk(c)

    for b in root.children:
        if b.prelude.startswith(THEMED_SUPPORTS):
            walk(b)
    return out


def css_violations(css: str) -> list[str]:
    root = parse_css(css)
    overrides = _top_level_overrides(root)
    problems: list[str] = []

    def covered(b: Block) -> bool:
        x: Block | None = b
        while x is not None and x is not root:
            if x.marked or x.prelude in overrides:
                return True
            if x.is_at("@keyframes"):
                return False  # a keyframe can't hold @supports: needs (b) or (c)
            if not x.prelude.startswith("@") and _themed(x):
                return True
            if x.prelude.startswith("@") and x is not b:
                return False  # @media etc.: the rule itself must be covered
            x = x.parent
        return False

    def walk(b: Block) -> None:
        for c in b.children:
            if c.prelude.startswith(SKIPPED_BLOCKS):
                continue
            for line, decl in c.own:
                bad = colour_literals(decl)
                if bad and not covered(c):
                    sel = c.prelude
                    if c.parent is not None and c.parent.is_at("@keyframes"):
                        sel = f"{c.parent.prelude} {{ {sel} }}"
                    problems.extend(
                        f"game.css:{line}: {sel}: unthemed colour {lit} ({CSS_HINT})" for lit in bad
                    )
            walk(c)

    walk(root)
    return problems


def test_stylesheet_colours_are_themed_or_marked_fixed() -> None:
    problems = css_violations(SRC.read_text())
    assert not problems, "\n".join(problems)


def test_css_guard_bites() -> None:
    assert css_violations(".x{color:#ff0000}") == [
        f"game.css:1: .x: unthemed colour #ff0000 ({CSS_HINT})"
    ]
    assert css_violations(".x{color:rgb(255 0 0 / .5)}")
    assert css_violations(".x{color:red}")
    assert css_violations("@keyframes k{to{color:#f00}}")
    # neutral, themed, fixed and skipped blocks are fine
    assert not css_violations(".x{color:#fff;background:rgb(0 0 0 / .4);border:1px solid #333}")
    assert not css_violations(
        ".x{color:#f00;@supports (color: color-mix(in srgb, red, red)){color:var(--th-wrong)}}"
    )
    assert not css_violations(
        "@keyframes k{to{color:#f00}}"
        "@supports (color: color-mix(in srgb, red, red)){@keyframes k{to{color:var(--a)}}}"
    )
    assert not css_violations("/* theme: fixed — wood */\n.x{color:#a0522d}")
    assert not css_violations(".x{color:#a0522d; /* theme: fixed — wood */}")
    assert not css_violations(":root{--a:#f00}@theme{--b:#0f0}")
    assert not css_violations("#wager-done{font-family:Impact;color:var(--color-jeopardy-blue)}")


# ---- pages and scripts --------------------------------------------------------------------------

HUES = [
    "red",
    "orange",
    "amber",
    "yellow",
    "lime",
    "green",
    "emerald",
    "teal",
    "cyan",
    "sky",
    "blue",
    "indigo",
    "violet",
    "purple",
    "fuchsia",
    "pink",
    "rose",
]
UTILS = [
    "bg",
    "text",
    "border",
    "border-[trblxyse]",
    "ring",
    "ring-offset",
    "outline",
    "from",
    "via",
    "to",
    "fill",
    "stroke",
    "shadow",
    "decoration",
    "divide",
    "accent",
    "caret",
    "placeholder",
]
PALETTE = re.compile(
    r"(?<![\w-])((?:[\w-]+:)*(?:" + "|".join(UTILS) + r")-(?:" + "|".join(HUES) + r")"
    r"-(?:50|[1-9]00|950)(?:/\d+)?)(?![\w-])"
)
QUOTED_HEX = re.compile(r"""["'`][^"'`\n]*?(#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{3}))(?![\w-])""")


def page_files() -> list[Path]:
    files = sorted(PAGES.glob("*.html")) + sorted(STATIC.glob("*.js"))
    return [f for f in files if not f.name.endswith(".min.js")]


def page_counts() -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for f in page_files():
        text = f.read_text()
        found: Counter[str] = Counter(m.group(1) for m in PALETTE.finditer(text))
        found.update(
            m.group(1).lower()
            for m in QUOTED_HEX.finditer(text)
            if not _is_neutral_hex(m.group(1)[1:])
        )
        if found:
            out[f.relative_to(ROOT).as_posix()] = dict(sorted(found.items()))
    return out


def baseline_problems(now: dict[str, dict[str, int]], base: dict[str, dict[str, int]]) -> list[str]:
    problems: list[str] = []
    for fname, tokens in now.items():
        for tok, n in tokens.items():
            was = base.get(fname, {}).get(tok, 0)
            if n > was:
                problems.append(
                    f"{fname}: {tok} x{n} (baseline {was}) bypasses the colour theme: {PAGE_HINT}"
                )
    for fname, tokens in base.items():
        for tok, was in tokens.items():
            n = now.get(fname, {}).get(tok, 0)
            if n < was:
                problems.append(
                    f"{fname}: {tok} x{n} (baseline {was}): baseline is stale, lower it: "
                    "uv run python -m tests.test_theme_guard --update-baseline"
                )
    return problems


def write_baseline() -> None:
    BASELINE.write_text(json.dumps(page_counts(), indent=2, sort_keys=True) + "\n")


def test_pages_and_scripts_match_theme_baseline() -> None:
    if os.environ.get("THEME_BASELINE_UPDATE"):
        write_baseline()
    base = json.loads(BASELINE.read_text())
    problems = baseline_problems(page_counts(), base)
    assert not problems, "\n".join(problems)


def test_page_guard_bites() -> None:
    hits = [m.group(1) for m in PALETTE.finditer('class="hover:bg-emerald-500/40 text-red-300"')]
    assert hits == ["hover:bg-emerald-500/40", "text-red-300"]
    for ok in ("bg-slate-800", "text-white", "bg-jeopardy-gold", "border-team-left", "bg-black/40"):
        assert not PALETTE.search(ok)
    assert [m.group(1) for m in QUOTED_HEX.finditer("el.style.color = '#ff0000';")] == ["#ff0000"]
    now = {"a.js": {"bg-red-500": 2}}
    assert baseline_problems(now, {"a.js": {"bg-red-500": 2}}) == []
    assert "bypasses" in baseline_problems(now, {"a.js": {"bg-red-500": 1}})[0]
    assert "stale" in baseline_problems(now, {"a.js": {"bg-red-500": 3}})[0]


if __name__ == "__main__":
    if "--update-baseline" in sys.argv:
        write_baseline()
        print(f"wrote {BASELINE.relative_to(ROOT)}")
    else:
        print(__doc__)
