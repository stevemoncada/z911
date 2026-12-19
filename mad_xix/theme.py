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
        "Pairs with board_deep (the darker end of the gradients) and text.",
    ),
    ThemeSlot(
        "board_deep",
        "#01018a",
        "Darker companion of board: deep gradient ends, shadows and panels. "
        "Keep it darker than board.",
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
        "clock); the phone's grey locked-out / missed states are tints of it. Pairs with accent.",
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
        "Should stand out from the three team colors.",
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
        "clue screen, and the bright rays of the Daily Double / join-QR sunburst.",
    ),
    ThemeSlot(
        "buzzer",
        "#c8102e",
        "The phone's big BUZZ button when buzzers are open (its locked state is a dark tint "
        "of it). Pairs with wrong (the button's highlight) and text.",
    ),
    ThemeSlot(
        "times_up",
        "#d0101f",
        "Deep red of the TIME'S UP band on the TV and the phone's too-early flash. Text on "
        "it is the text slot.",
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


def theme_css(theme: Mapping[str, str]) -> str:
    """``:root{--theme-<slot>:#hex;...}`` for the overrides only; ``""`` when there are none."""
    decls = [f"--theme-{n}:{theme[n]}" for n in THEME_SLOTS if theme.get(n)]
    return ":root{" + ";".join(decls) + "}" if decls else ""
