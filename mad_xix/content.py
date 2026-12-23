"""Content model: what Steve authors (via MCP) and the engine plays.

Terminology: ``clue`` is the text read aloud (the show's "answer"); ``response`` is what the
players must say (the show's "question"). ``response`` and ``note`` are host-only until revealed;
a category's optional ``intro`` (read aloud as its title is revealed) is host-only always.
The optional ``tiebreaker`` clue is played only if Final ends with a tie for the top score (engine
``play_tiebreaker``); it needs a clue and a response to be playable.

Clue values are not stored: they are derived from the round and row
(Single $200-$1,000, Double $400-$2,000), so they can never drift from the rules.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, cast

TeamId = Literal["left", "center", "right"]
TEAMS: tuple[TeamId, ...] = ("left", "center", "right")
DEFAULT_TEAM_NAMES: dict[TeamId, str] = {"left": "Left", "center": "Center", "right": "Right"}

RoundId = Literal["single", "double"]
ROUNDS: tuple[RoundId, ...] = ("single", "double")

NUM_CATEGORIES = 6
NUM_ROWS = 5
ROUND_BASE_VALUE: dict[RoundId, int] = {"single": 200, "double": 400}
DAILY_DOUBLE_COUNT: dict[RoundId, int] = {"single": 1, "double": 2}


class ContentError(ValueError):
    """Content that cannot be loaded into the fixed 6x5 board shape."""


def is_team(value: object) -> bool:
    return value in TEAMS


def as_team(value: object) -> TeamId:
    if not is_team(value):
        raise ContentError(f"unknown team {value!r}; expected one of {', '.join(TEAMS)}")
    return cast(TeamId, value)


# Player names (typed on the phone, shown on the TV/host when that phone buzzes): plain ASCII
# letters and digits, single spaces between words, 1-20 characters. No Unicode, no emoji.
PLAYER_NAME_MAX = 20
PLAYER_NAME_RE = re.compile(r"[A-Za-z0-9]+( [A-Za-z0-9]+)*")
PLAYER_NAME_RULE = (
    f"name must be 1-{PLAYER_NAME_MAX} letters or digits (A-Z, 0-9), single spaces between words"
)


def is_player_name(value: object) -> bool:
    """The strict rule, applied as-is (no trimming)."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= PLAYER_NAME_MAX
        and PLAYER_NAME_RE.fullmatch(value) is not None
    )


def normalize_player_name(value: object) -> str | None:
    """Trim and collapse runs of spaces, then apply the strict rule; ``None`` if invalid."""
    if not isinstance(value, str):
        return None
    name = re.sub(r" {2,}", " ", value.strip())
    return name if is_player_name(name) else None


MAX_TEAM_NAME_LEN = 24


def normalize_team_names(names: object) -> dict[TeamId, str]:
    """Validate a partial ``{team: name}`` rename (host ``set_team_names`` and the MCP tool).

    Only the teams passed change (``None`` values are skipped); names are trimmed, a blank one
    means the default name ("Left"...), and anything over ``MAX_TEAM_NAME_LEN`` is refused.
    Raises ``ContentError`` (user-safe message) and changes nothing on bad input.
    """
    if not isinstance(names, Mapping):
        raise ContentError("names must be an object like {left: name, center: name, right: name}")
    out: dict[TeamId, str] = {}
    for key, value in names.items():
        team = as_team(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ContentError(f"{team} team name must be text")
        name = value.strip()
        if len(name) > MAX_TEAM_NAME_LEN:
            raise ContentError(f"{team} team name is too long (max {MAX_TEAM_NAME_LEN} characters)")
        out[team] = name or DEFAULT_TEAM_NAMES[team]
    return out


def apply_team_names(game: Game, names: object) -> None:
    """Validate ``names`` (see ``normalize_team_names``), then rename those teams in ``game``."""
    game.team_names.update(normalize_team_names(names))


def as_round(value: object) -> RoundId:
    if value not in ROUNDS:
        raise ContentError(f"unknown round {value!r}; expected one of {', '.join(ROUNDS)}")
    return value


def clue_value(round_id: RoundId, row: int) -> int:
    """Dollar value of a clue: row 0 is the top (cheapest) row."""
    return ROUND_BASE_VALUE[round_id] * (row + 1)


def top_value(round_id: RoundId) -> int:
    return clue_value(round_id, NUM_ROWS - 1)


def _str(d: dict[str, Any], key: str) -> str:
    v = d.get(key, "")
    return "" if v is None else str(v)


@dataclass
class Clue:
    clue: str = ""
    response: str = ""
    note: str = ""
    daily_double: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "clue": self.clue,
            "response": self.response,
            "note": self.note,
            "daily_double": self.daily_double,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Clue:
        return cls(
            clue=_str(d, "clue"),
            response=_str(d, "response"),
            note=_str(d, "note"),
            daily_double=bool(d.get("daily_double", False)),
        )


def _blank_clues() -> list[Clue]:
    return [Clue() for _ in range(NUM_ROWS)]


@dataclass
class Category:
    title: str = ""
    clues: list[Clue] = field(default_factory=_blank_clues)
    # Host-only line read aloud when the title is revealed (e.g. "each response is one word").
    intro: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "intro": self.intro,
            "clues": [c.to_dict() for c in self.clues],
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Category:
        raw = d.get("clues") or []
        if len(raw) > NUM_ROWS:
            raise ContentError(f"a category has {NUM_ROWS} clues, got {len(raw)}")
        clues = [Clue.from_dict(c) for c in raw]
        clues += [Clue() for _ in range(NUM_ROWS - len(clues))]
        return cls(title=_str(d, "title"), clues=clues, intro=_str(d, "intro"))


def _blank_categories() -> list[Category]:
    return [Category() for _ in range(NUM_CATEGORIES)]


@dataclass
class Round:
    categories: list[Category] = field(default_factory=_blank_categories)

    def clue(self, cat: int, row: int) -> Clue:
        return self.categories[cat].clues[row]

    def daily_double_cells(self) -> list[tuple[int, int]]:
        return [
            (ci, ri)
            for ci, cat in enumerate(self.categories)
            for ri, c in enumerate(cat.clues)
            if c.daily_double
        ]

    def to_dict(self) -> dict[str, Any]:
        return {"categories": [c.to_dict() for c in self.categories]}

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Round:
        raw = d.get("categories") or []
        if len(raw) > NUM_CATEGORIES:
            raise ContentError(f"a round has {NUM_CATEGORIES} categories, got {len(raw)}")
        cats = [Category.from_dict(c) for c in raw]
        cats += [Category() for _ in range(NUM_CATEGORIES - len(cats))]
        return cls(categories=cats)


@dataclass
class FinalClue:
    category: str = ""
    clue: str = ""
    response: str = ""
    note: str = ""  # host-only (pronunciation, alternates); old JSON loads blank

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "clue": self.clue,
            "response": self.response,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FinalClue:
        return cls(
            category=_str(d, "category"),
            clue=_str(d, "clue"),
            response=_str(d, "response"),
            note=_str(d, "note"),
        )


@dataclass
class TiebreakerClue:
    """One sudden-death clue, played only if Final ends with a tie for the top score."""

    category: str = ""
    clue: str = ""
    response: str = ""
    note: str = ""

    @property
    def playable(self) -> bool:
        """Has a clue and a response (a blank category shows as "Tiebreaker")."""
        return bool(self.clue.strip() and self.response.strip())

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "clue": self.clue,
            "response": self.response,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TiebreakerClue:
        return cls(
            category=_str(d, "category"),
            clue=_str(d, "clue"),
            response=_str(d, "response"),
            note=_str(d, "note"),
        )


TIEBREAKER_WARNING = "warning: only needed if Final ends in a tie"


@dataclass
class Game:
    single: Round = field(default_factory=Round)
    double: Round = field(default_factory=Round)
    final: FinalClue = field(default_factory=FinalClue)
    tiebreaker: TiebreakerClue = field(default_factory=TiebreakerClue)
    team_names: dict[TeamId, str] = field(default_factory=lambda: dict(DEFAULT_TEAM_NAMES))
    theme: dict[str, str] = field(default_factory=dict)

    def round(self, round_id: RoundId) -> Round:
        return self.single if round_id == "single" else self.double

    def team_name(self, team: TeamId) -> str:
        return self.team_names.get(team) or DEFAULT_TEAM_NAMES[team]

    def validate(self) -> list[str]:
        """Human-readable problems (empty slots, missing responses, too many Daily Doubles).
        Empty = ready. Fewer Daily Doubles than allowed is only a warning: the rest are placed
        randomly at the round's first pick (``engine.pick_daily_doubles``)."""
        problems: list[str] = []
        for rid in ROUNDS:
            rnd = self.round(rid)
            for ci, cat in enumerate(rnd.categories):
                where = f"{rid} category {ci + 1}"
                if not cat.title.strip():
                    problems.append(f"{where}: missing title")
                for ri, c in enumerate(cat.clues):
                    slot = f"{where} ${clue_value(rid, ri)}"
                    if not c.clue.strip():
                        problems.append(f"{slot}: missing clue")
                    if not c.response.strip():
                        problems.append(f"{slot}: missing response")
            n = len(rnd.daily_double_cells())
            want = DAILY_DOUBLE_COUNT[rid]
            if n > want:
                problems.append(f"{rid}: {n} Daily Doubles set, expected {want}")
        for key in ("category", "clue", "response"):
            if not getattr(self.final, key).strip():
                problems.append(f"final: missing {key}")
        return problems

    def warnings(self) -> list[str]:
        """Gaps that don't stop the game from being played: unflagged Daily Doubles (placed
        randomly), the tiebreaker, answer leaks, duplicate responses and long text (see
        ``mad_xix.checks``)."""
        from mad_xix.checks import content_warnings  # lazy: checks imports from here

        dds = []
        for rid in ROUNDS:
            n = len(self.round(rid).daily_double_cells())
            want = DAILY_DOUBLE_COUNT[rid]
            if n < want:
                dds.append(f"{rid}: {n} of {want} Daily Doubles set (the rest are placed randomly)")
        tb = self.tiebreaker
        missing = [k for k in ("category", "clue", "response") if not getattr(tb, k).strip()]
        if len(missing) == 3:
            found = [f"tiebreaker: missing ({TIEBREAKER_WARNING})"]
        else:
            found = [f"tiebreaker: missing {k} ({TIEBREAKER_WARNING})" for k in missing]
        return dds + found + content_warnings(self)

    def to_dict(self) -> dict[str, Any]:
        return {
            "single": self.single.to_dict(),
            "double": self.double.to_dict(),
            "final": self.final.to_dict(),
            "tiebreaker": self.tiebreaker.to_dict(),
            "team_names": {t: self.team_name(t) for t in TEAMS},
            "theme": dict(self.theme),
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Game:
        names = dict(DEFAULT_TEAM_NAMES)
        for k, v in (d.get("team_names") or {}).items():
            names[as_team(k)] = str(v)
        from mad_xix.theme import normalize_theme  # lazy: theme imports ContentError from here

        theme = {k: v for k, v in normalize_theme(d.get("theme") or {}).items() if v}
        return cls(
            single=Round.from_dict(d.get("single") or {}),
            double=Round.from_dict(d.get("double") or {}),
            final=FinalClue.from_dict(d.get("final") or {}),
            tiebreaker=TiebreakerClue.from_dict(d.get("tiebreaker") or {}),
            team_names=names,
            theme=theme,
        )
