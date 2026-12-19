"""Per-game color themes: the slot registry, validation and CSS generation.

A theme is a ``{slot: "#rrggbb"}`` dict of overrides stored on ``Game.theme``; any slot left out
keeps its default (today's look). Colors only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mad_xix.content import ContentError

if TYPE_CHECKING:
    from mad_xix.content import Game

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class ThemeSlot:
    name: str
    default: str
    paints: str


_SLOTS = (
    ThemeSlot(
        "board",
        "#060ce9",
        "Main background blue: board, clue cards, phone and host backgrounds. "
        "Pairs with board_deep (the darker end of the gradients) and text. Setting it also fills "
        "in board_light, board_deep, ink and control when those are unset.",
    ),
    ThemeSlot(
        "board_deep",
        "#01018a",
        "Darker companion of board: deep gradient ends, shadows and panels. "
        "Keep it darker than board. Unset: board mixed ~41% toward black.",
    ),
    ThemeSlot(
        "accent",
        "#ffcc00",
        "Gold highlight: dollar values, category titles' glow, Daily Double, winner text, "
        "buttons. Must read on board and ink.",
    ),
    ThemeSlot(
        "ink",
        "#05051f",
        "Near-black used for text on accent and for the darkest surfaces (TV stage, answer-band "
        "clock); the phone's grey locked-out / missed states are tints of it. Pairs with accent. "
        "Unset while board is set: board mixed ~90% toward black.",
    ),
    ThemeSlot(
        "text",
        "#ffffff",
        "Main text color on board and board_deep surfaces (TV text, buzzer labels, flashes; "
        "translucent text is a tint of it). Needs strong contrast with board.",
    ),
    ThemeSlot(
        "control",
        "#7fe3ff",
        "Podium outline for the team in control (picks next) on the TV. "
        "Should stand out from the three team colors. Unset while board is set: accent mixed ~45% "
        "toward white.",
    ),
    ThemeSlot(
        "team_left",
        "#ff6a13",
        "Left team: podium, buzz wash, answer band, phone buzzer. "
        "Keep distinct from the other two teams.",
    ),
    ThemeSlot(
        "team_center",
        "#12b76a",
        "Center team: podium, buzz wash, answer band, phone buzzer. "
        "Keep distinct from the other two teams.",
    ),
    ThemeSlot(
        "team_right",
        "#b44dff",
        "Right team: podium, buzz wash, answer band, phone buzzer. "
        "Keep distinct from the other two teams.",
    ),
    ThemeSlot(
        "right",
        "#7dff9a",
        "Correct marks: .outcome.good and the Final reveal's Right mark (.fr-row.good) text "
        "on the board. Light green that reads on board.",
    ),
    ThemeSlot(
        "wrong",
        "#ff4b3e",
        "Wrong red: last-seconds countdown number and bar on the TV answer band, Wrong marks "
        "and negative scores (a lighter tint), the phone buzzer's hurry state and the bright "
        "highlight of its BUZZ face. Should read on board and the team colors.",
    ),
    ThemeSlot(
        "board_light",
        "#0a12f0",
        "Lighter companion of board: top highlight of the board tiles, podium scores and "
        "clue screen, and the bright rays of the Daily Double / join-QR sunburst. Unset while "
        "board "
        "is set: board mixed ~3% toward white.",
    ),
    ThemeSlot(
        "buzzer",
        "#c8102e",
        "The phone's big BUZZ button when buzzers are open (its locked state is a dark tint "
        "of it). Pairs with wrong (the button's highlight) and text. Unset while wrong is set: "
        "wrong mixed ~25% toward black.",
    ),
    ThemeSlot(
        "times_up",
        "#d0101f",
        "Deep red of the TIME'S UP band on the TV and the phone's too-early flash. Text on "
        "it is the text slot. Unset while wrong is set: wrong mixed ~25% toward black.",
    ),
)

THEME_SLOTS: dict[str, ThemeSlot] = {s.name: s for s in _SLOTS}


def normalize_theme(colors: object) -> dict[str, str]:
    """Validate ``colors`` ({slot: "#rrggbb"}); returns lower-cased hex. Raises ``ContentError``.

    A blank string is allowed (it means "remove this override" to ``apply_theme``).
    """
    if not isinstance(colors, Mapping):
        raise ContentError("theme must be an object of slot -> #rrggbb")
    out: dict[str, str] = {}
    for slot, value in colors.items():
        if slot not in THEME_SLOTS:
            raise ContentError(f"unknown theme slot {slot!r} (known: {', '.join(THEME_SLOTS)})")
        if not isinstance(value, str):
            raise ContentError(f"theme slot {slot}: color must be a string like #rrggbb")
        v = value.strip()
        if v == "":
            out[slot] = ""
        elif HEX_RE.match(v):
            out[slot] = v.lower()
        else:
            raise ContentError(f"theme slot {slot}: {value!r} is not a #rrggbb color")
    return out


def apply_theme(game: Game, colors: Mapping[str, str], reset: bool = False) -> None:
    """Merge ``colors`` into ``game.theme`` (blank deletes a slot); ``reset`` clears first."""
    clean = normalize_theme(colors)
    if reset:
        game.theme.clear()
    for slot, value in clean.items():
        if value == "":
            game.theme.pop(slot, None)
        else:
            game.theme[slot] = value


def effective_palette(theme: Mapping[str, str]) -> dict[str, str]:
    """Every slot with its color: the override if set, else the default."""
    return {name: theme.get(name) or slot.default for name, slot in THEME_SLOTS.items()}


def _rgb(h: str) -> tuple[int, int, int]:
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


def _mix(a: str, b: str, t: float) -> str:
    """``a`` moved fraction ``t`` of the way toward ``b`` (sRGB, linear), as ``#rrggbb``."""
    ca, cb = _rgb(a), _rgb(b)
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(ca, cb, strict=True))


def expand_theme(theme: Mapping[str, str]) -> dict[str, str]:
    """The overrides plus fill-ins for related slots left unset, so a partial theme never lets the
    default blue / red leak through. Explicit slots always win; ``{}`` stays ``{}``.

    board -> board_light (3% white), board_deep (41% black), ink (90% black);
    board or accent -> control (accent, 45% white); wrong -> buzzer, times_up (25% black).
    """
    out = {k: v for k, v in theme.items() if v}
    fill: dict[str, str] = {}
    if out.get("board"):
        board = out["board"]
        fill["board_light"] = _mix(board, "#ffffff", 0.03)
        fill["board_deep"] = _mix(board, "#000000", 0.41)
        fill["ink"] = _mix(board, "#000000", 0.9)
        fill["control"] = _mix(out.get("accent") or THEME_SLOTS["accent"].default, "#ffffff", 0.45)
    if out.get("wrong"):
        fill["buzzer"] = _mix(out["wrong"], "#000000", 0.25)
        fill["times_up"] = _mix(out["wrong"], "#000000", 0.25)
    for k, v in fill.items():
        out.setdefault(k, v)
    return out


def theme_css(theme: Mapping[str, str]) -> str:
    """``:root{--theme-<slot>:#hex;...}`` for the overrides only; ``""`` when there are none."""
    decls = [f"--theme-{n}:{theme[n]}" for n in THEME_SLOTS if theme.get(n)]
    return ":root{" + ";".join(decls) + "}" if decls else ""
