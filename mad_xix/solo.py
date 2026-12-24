"""Solitaire mode: one player, self-graded, a full game (Single, Double, Final) on a phone.

``SoloRun`` is a small, pure state machine over a ``Game`` (content read live, so mid-run edits
change only text) and a ``SoloState`` (the JSON snapshot ``mad_xix.store`` keeps in
``solo_runs.state``). It never touches the party game: no ``GameEngine``, hub, scheduler or
party settings.

Time
----
Timers are stored **deadlines** (epoch seconds from the injected ``now`` clock), not scheduled
callbacks. Every action first calls ``settle()``, which applies expired deadlines in order, each
at its own deadline (not at "now"), so a run left mid-clue resolves exactly as if the page had
stayed open::

    reading --deadline--> open (buzz window starts at the reading deadline)
    open --deadline, no buzz--> revealed (outcome "unanswered", no score change)
    answering / dd_answering / final_answering --deadline--> times_up (still gradeable)

Reading time = ``max(2, 1 + len(clue) / reading_speed)`` s. A buzz during reading locks the
buzzer for ``early_lockout`` s (buzzers still open on schedule). Settings (per user, see
``SOLO_SETTING_LIMITS``) are passed in; a change applies to the next timer started.

Phases (``SoloPhase``)::

    reveal --reveal_category x6 | reveal_all_categories--> board
    board --pick--> reading --> open --buzz--> answering --reveal--> revealed --grade--> revealed
    board --pick (DD)--> dd_wager --set_wager--> dd_answering --reveal--> revealed --grade-->
    revealed (graded or unanswered) --back_to_board--> board | next round when the board is clear
    reading | open --skip--> revealed (outcome "unanswered", same as the buzz window running out)
    reveal/board --end_round--> next round (Single -> Double -> Final)
    final_wager --set_wager--> final_answering --reveal--> final_revealed --grade--> finished

Scoring: Right +value (DD/Final: +wager), Wrong -value, unanswered no change. DD wager
$5..max(score, round top value); Final $0..max(0, score). ``undo`` reverses the latest grade:
still on that clue -> back to revealed, ungraded; else only the score and cell outcome revert
(cell stays played). An unanswered clue (timeout or ``skip``) has no grade, so nothing to undo:
an undo there reverses the grade before it. Undoing the Final grade goes from ``finished`` back
to ``final_revealed``.

Privacy: ``view()`` carries a clue's ``response`` / ``note`` only once it is revealed in this run
(the Final's only at ``final_revealed``), never a hidden category's title or intro.

Revealed-clue copy (Z91-1060, for clue ratings): when a clue's response is revealed (``reveal``,
a no-buzz/``skip`` ending, the Final reveal) the run copies ``category_title, category_intro,
clue, response, note`` (``ClueCopy``) into that cell's record (``Cell.copy``; the Final's into
``SoloState.final_copy``), so later game edits never change what a rating refers to. A winning
buzz records ``buzz_ms`` (ms since the buzz window opened) on the current clue and its cell; a
Daily Double's wager is kept on the cell too. ``revealed_clue()`` reads them back (old snapshots
without a copy fall back to live content). The copies are snapshot-only: ``view()`` never
carries them.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, cast

from .content import (
    NUM_CATEGORIES,
    NUM_ROWS,
    ROUNDS,
    Game,
    RoundId,
    clue_value,
    top_value,
)
from .engine import (
    MIN_DD_WAGER,
    GameError,
    Seconds,
    SettingLimit,
    cell_key,
    pick_daily_doubles,
)
from .theme import expand_theme

SOLO_SNAPSHOT_VERSION = 1
MIN_READING_SECONDS = 2.0

# ---- settings (per user, shared by all their runs; never party settings) ----------------------

SOLO_SETTING_LIMITS: dict[str, SettingLimit] = {
    "reading_speed": SettingLimit(default=15, min=8, max=30, step=1),  # chars/s
    "buzz_window": SettingLimit(default=10, min=3, max=30, step=1),
    "answer": SettingLimit(default=10, min=5, max=60, step=1),
    "early_lockout": SettingLimit(default=1.0, min=0.25, max=3.0, step=0.25, whole=False),
    "final": SettingLimit(default=60, min=15, max=180, step=1),
}


def default_solo_settings() -> dict[str, Seconds]:
    return {k: lim.default for k, lim in SOLO_SETTING_LIMITS.items()}


def solo_settings_from(raw: object) -> dict[str, Seconds]:
    """Settings from stored JSON: missing or invalid values fall back to the default."""
    out = default_solo_settings()
    if isinstance(raw, Mapping):
        for k, lim in SOLO_SETTING_LIMITS.items():
            v = lim.normalize(raw.get(k))
            if v is not None:
                out[k] = v
    return out


def validate_solo_settings(raw: object) -> dict[str, Seconds]:
    """Strict version for a settings PUT: every passed key must be known and valid. Returns the
    full settings with the passed values applied over the defaults (call with the merged dict)."""
    if not isinstance(raw, Mapping):
        raise GameError("settings must be an object")
    out = default_solo_settings()
    for k, v in raw.items():
        lim = SOLO_SETTING_LIMITS.get(str(k))
        if lim is None:
            raise GameError(f"unknown setting {k!r}")
        n = lim.normalize(v)
        if n is None:
            raise GameError(f"{k} must be between {lim.min} and {lim.max} (step {lim.step})")
        out[str(k)] = n
    return out


def reading_seconds(clue: str, reading_speed: Seconds) -> float:
    return max(MIN_READING_SECONDS, 1 + len(clue) / float(reading_speed))


# ---- state ----------------------------------------------------------------------------------


class SoloPhase(StrEnum):
    REVEAL = "reveal"  # Single/Double: category titles still being revealed
    BOARD = "board"
    READING = "reading"  # clue up, buzzer not open yet (early buzz -> lockout)
    OPEN = "open"  # buzz window running
    ANSWERING = "answering"  # buzzed in; answer clock running (or times_up)
    DD_WAGER = "dd_wager"
    DD_ANSWERING = "dd_answering"
    REVEALED = "revealed"  # response shown; ungraded, graded or unanswered
    FINAL_WAGER = "final_wager"  # Final category shown, wager keypad
    FINAL_ANSWERING = "final_answering"
    FINAL_REVEALED = "final_revealed"
    FINISHED = "finished"


class SoloTimer(StrEnum):
    READING = "reading"
    BUZZ_WINDOW = "buzz_window"
    ANSWER = "answer"
    FINAL = "final"


class SoloBuzz(StrEnum):
    WON = "won"  # in time: answering, answer clock started
    EARLY = "early"  # during reading: buzzer locked for ``early_lockout`` s
    LOCKED_OUT = "locked_out"  # still inside an early-buzz lockout; nothing changes
    TOO_LATE = "too_late"  # the buzz window had already closed (clue is unanswered)


RoundName = Literal["single", "double", "final"]
SoloOutcome = Literal["correct", "wrong", "unanswered"]
_OUTCOMES: frozenset[str] = frozenset({"correct", "wrong", "unanswered"})
FINAL_KEY = "final"
# Engine outcome -> the word clue ratings store (``clue_ratings.outcome``).
RATING_OUTCOMES: dict[str, str] = {"correct": "right", "wrong": "wrong", "unanswered": "unanswered"}

SOLO_ACTIONS = frozenset(
    {
        "reveal_category",
        "reveal_all_categories",
        "pick",
        "buzz",
        "skip",
        "reveal",
        "grade",
        "back_to_board",
        "set_wager",
        "end_round",
        "undo",
    }
)


@dataclass
class Timer:
    kind: SoloTimer
    deadline: float
    duration: float

    def to_dict(self) -> dict[str, Any]:
        return {"kind": str(self.kind), "deadline": self.deadline, "duration": self.duration}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Timer:
        return cls(SoloTimer(d["kind"]), _num(d["deadline"]), _num(d["duration"]))


@dataclass
class ClueCopy:
    """The clue as it was revealed in this run (text only)."""

    category_title: str = ""
    category_intro: str = ""
    clue: str = ""
    response: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "category_title": self.category_title,
            "category_intro": self.category_intro,
            "clue": self.clue,
            "response": self.response,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> ClueCopy:
        if not isinstance(d, Mapping):
            raise TypeError("expected an object")
        vals = {k: d.get(k, "") for k in _COPY_FIELDS}
        if not all(isinstance(v, str) for v in vals.values()):
            raise TypeError("expected text")
        return cls(**vals)


_COPY_FIELDS = ("category_title", "category_intro", "clue", "response", "note")


@dataclass
class Cell:
    outcome: SoloOutcome | None = None  # None: picked, not (yet / any more) graded
    delta: int = 0
    copy: ClueCopy | None = None  # set when the response is revealed
    buzz_ms: int | None = None  # winning buzz, ms after the buzz window opened
    wager: int | None = None  # Daily Double wager (kept for ratings made later)

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "delta": self.delta,
            "copy": None if self.copy is None else self.copy.to_dict(),
            "buzz_ms": self.buzz_ms,
            "wager": self.wager,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Cell:
        # Fields added in Z91-1060 load tolerantly: bad or missing -> None.
        return cls(
            _outcome(d.get("outcome")),
            _int(d.get("delta", 0)),
            copy=_load_or_none(ClueCopy.from_dict, d.get("copy")),
            buzz_ms=_try(lambda: _ms(d["buzz_ms"]), None),
            wager=_try(lambda: _int(d["wager"]), None),
        )


@dataclass
class CurrentClue:
    round: RoundId
    cat: int
    row: int
    daily_double: bool = False
    wager: int | None = None
    revealed: bool = False
    outcome: SoloOutcome | None = None
    buzz_ms: int | None = None  # winning buzz, ms after the buzz window opened

    @property
    def key(self) -> str:
        return cell_key(self.round, self.cat, self.row)

    @property
    def value(self) -> int:
        return clue_value(self.round, self.row)

    def to_dict(self) -> dict[str, Any]:
        return {
            "round": self.round,
            "cat": self.cat,
            "row": self.row,
            "daily_double": self.daily_double,
            "wager": self.wager,
            "revealed": self.revealed,
            "outcome": self.outcome,
            "buzz_ms": self.buzz_ms,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CurrentClue:
        rid = d["round"]
        if rid not in ROUNDS:
            raise ValueError("bad round")
        cat, row = _int(d["cat"]), _int(d["row"])
        if not (0 <= cat < NUM_CATEGORIES and 0 <= row < NUM_ROWS):
            raise ValueError("bad cell")
        wager = d.get("wager")
        return cls(
            round=cast(RoundId, rid),
            cat=cat,
            row=row,
            daily_double=bool(d.get("daily_double", False)),
            wager=None if wager is None else _int(wager),
            revealed=bool(d.get("revealed", False)),
            outcome=_outcome(d.get("outcome")),
            buzz_ms=_try(lambda: _ms(d["buzz_ms"]), None),
        )


@dataclass
class GradeRecord:
    key: str  # cell key, or "final"
    delta: int
    outcome: SoloOutcome

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "delta": self.delta, "outcome": self.outcome}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> GradeRecord:
        out = _outcome(d.get("outcome"))
        if out is None:
            raise ValueError("bad outcome")
        return cls(str(d["key"]), _int(d["delta"]), out)


@dataclass
class SoloState:
    phase: SoloPhase = SoloPhase.REVEAL
    round: RoundName = "single"
    categories_revealed: int = 0
    daily_doubles: dict[RoundId, list[str]] = field(default_factory=dict)
    played: dict[str, Cell] = field(default_factory=dict)
    score: int = 0
    current: CurrentClue | None = None
    timer: Timer | None = None
    times_up: bool = False  # current answer / Final clock ran out (still gradeable)
    buzz_locked_until: float | None = None  # early-buzz lockout deadline (current clue)
    final_wager: int | None = None
    final_outcome: SoloOutcome | None = None
    final_copy: ClueCopy | None = None  # the Final as revealed in this run
    undo: list[GradeRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": SOLO_SNAPSHOT_VERSION,
            "phase": str(self.phase),
            "round": self.round,
            "categories_revealed": self.categories_revealed,
            "daily_doubles": {k: list(v) for k, v in self.daily_doubles.items()},
            "played": {k: c.to_dict() for k, c in self.played.items()},
            "score": self.score,
            "current": None if self.current is None else self.current.to_dict(),
            "timer": None if self.timer is None else self.timer.to_dict(),
            "times_up": self.times_up,
            "buzz_locked_until": self.buzz_locked_until,
            "final_wager": self.final_wager,
            "final_outcome": self.final_outcome,
            "final_copy": None if self.final_copy is None else self.final_copy.to_dict(),
            "undo": [r.to_dict() for r in self.undo],
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> SoloState:
        """Tolerant load: a missing or malformed field gets its safe default."""
        s = cls()
        s.round = _try(lambda: _round_name(d["round"]), "single")
        default_phase = SoloPhase.FINAL_WAGER if s.round == "final" else SoloPhase.REVEAL
        s.phase = _try(lambda: SoloPhase(d["phase"]), default_phase)
        s.categories_revealed = _try(
            lambda: max(0, min(NUM_CATEGORIES, _int(d["categories_revealed"]))), 0
        )
        s.daily_doubles = _try(
            lambda: {
                cast(RoundId, k): [str(x) for x in v]
                for k, v in d["daily_doubles"].items()
                if k in ROUNDS
            },
            {},
        )
        played: dict[str, Cell] = {}
        raw_played = d.get("played")
        if isinstance(raw_played, Mapping):
            for k, v in raw_played.items():
                cell = _load_or_none(Cell.from_dict, v)
                if cell is not None:
                    played[str(k)] = cell
        s.played = played
        s.score = _try(lambda: _int(d["score"]), 0)
        s.current = _try(lambda: CurrentClue.from_dict(d["current"]), None)
        s.timer = _try(lambda: Timer.from_dict(d["timer"]), None)
        s.times_up = bool(d.get("times_up", False))
        s.buzz_locked_until = _try(lambda: _num(d["buzz_locked_until"]), None)
        s.final_wager = _try(lambda: _int(d["final_wager"]), None)
        s.final_outcome = _try(lambda: _outcome(d["final_outcome"]), None)
        s.final_copy = _load_or_none(ClueCopy.from_dict, d.get("final_copy"))
        undo: list[GradeRecord] = []
        raw_undo = d.get("undo")
        if isinstance(raw_undo, list):
            for r in raw_undo:
                rec = _load_or_none(GradeRecord.from_dict, r)
                if rec is not None:
                    undo.append(rec)
        s.undo = undo
        s._repair()
        return s

    def _repair(self) -> None:
        """Make a hand-edited / partial snapshot playable instead of stuck: every phase gets
        the clue, wager and timer kind it needs (a timer that doesn't fit is dropped)."""
        clue_phases = {
            SoloPhase.READING,
            SoloPhase.OPEN,
            SoloPhase.ANSWERING,
            SoloPhase.DD_WAGER,
            SoloPhase.DD_ANSWERING,
            SoloPhase.REVEALED,
        }
        final_phases = {
            SoloPhase.FINAL_WAGER,
            SoloPhase.FINAL_ANSWERING,
            SoloPhase.FINAL_REVEALED,
            SoloPhase.FINISHED,
        }
        if self.round == "final":
            self.current, self.buzz_locked_until = None, None
            if self.phase not in final_phases:
                self.phase = SoloPhase.FINAL_WAGER
            if self.phase != SoloPhase.FINAL_WAGER and self.final_wager is None:
                self.phase = SoloPhase.FINAL_WAGER
            if self.phase in (SoloPhase.FINAL_WAGER, SoloPhase.FINAL_ANSWERING):
                self.final_copy = None  # not revealed yet
            if self.phase == SoloPhase.FINAL_WAGER:
                self.final_outcome = None
            if self.phase == SoloPhase.FINISHED and self.final_outcome is None:
                self.phase = SoloPhase.FINAL_REVEALED
            if self.phase == SoloPhase.FINAL_REVEALED and self.final_outcome is not None:
                self.phase = SoloPhase.FINISHED
            self._fit_timer()
            return
        if self.phase in final_phases:
            self.phase = SoloPhase.BOARD
        if self.phase in clue_phases and (self.current is None or self.current.round != self.round):
            self.phase, self.current = SoloPhase.BOARD, None
        if self.phase in (SoloPhase.REVEAL, SoloPhase.BOARD):
            self.current, self.timer, self.buzz_locked_until = None, None, None
            self.phase = (
                SoloPhase.BOARD if self.categories_revealed >= NUM_CATEGORIES else SoloPhase.REVEAL
            )
            return
        cur = self.current
        assert cur is not None
        if cur.key not in self.played:
            self.played[cur.key] = Cell(cur.outcome, 0)
        if cur.outcome is not None:
            self.phase = SoloPhase.REVEALED
        # Daily Double vs regular clue phases must match the clue.
        dd_phases = {SoloPhase.DD_WAGER, SoloPhase.DD_ANSWERING}
        regular = {SoloPhase.READING, SoloPhase.OPEN, SoloPhase.ANSWERING}
        if cur.daily_double and self.phase in regular:
            self.phase = SoloPhase.DD_WAGER if cur.wager is None else SoloPhase.DD_ANSWERING
        elif not cur.daily_double and self.phase in dd_phases:
            self.phase = SoloPhase.ANSWERING
        if self.phase == SoloPhase.DD_ANSWERING and cur.wager is None:
            self.phase = SoloPhase.DD_WAGER
        if self.phase == SoloPhase.DD_WAGER:
            cur.wager = None
        if self.phase == SoloPhase.REVEALED:
            cur.revealed = True
        elif not cur.revealed:
            self.played[cur.key].copy = None  # not revealed yet
        self._fit_timer()
        if self.phase in (SoloPhase.READING, SoloPhase.OPEN) and self.timer is None:
            # Can't resume a clock we don't have: the clue goes unanswered.
            self.mark_unanswered()

    def mark_unanswered(self) -> None:
        """The current regular clue ends with no buzz (buzz window ran out, or ``skip``):
        response shown, outcome ``unanswered``, no score change, no undo record."""
        cur = self.current
        assert cur is not None
        self.timer = None
        self.buzz_locked_until = None
        cur.revealed, cur.outcome = True, "unanswered"
        cell = self.played.setdefault(cur.key, Cell())
        cell.outcome, cell.delta = "unanswered", 0
        self.phase = SoloPhase.REVEALED

    def _fit_timer(self) -> None:
        """Drop a timer whose kind doesn't belong to the phase; an answer clock that's gone
        counts as run out (still gradeable)."""
        want = _PHASE_TIMER.get(self.phase)
        if self.timer is not None and self.timer.kind != want:
            self.timer = None
        if want in (SoloTimer.ANSWER, SoloTimer.FINAL) and self.timer is None:
            self.times_up = True
        if self.phase not in (SoloPhase.READING, SoloPhase.OPEN):
            self.buzz_locked_until = None


_PHASE_TIMER: dict[SoloPhase, SoloTimer] = {
    SoloPhase.READING: SoloTimer.READING,
    SoloPhase.OPEN: SoloTimer.BUZZ_WINDOW,
    SoloPhase.ANSWERING: SoloTimer.ANSWER,
    SoloPhase.DD_ANSWERING: SoloTimer.ANSWER,
    SoloPhase.FINAL_ANSWERING: SoloTimer.FINAL,
}


def _num(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError("expected a number")
    return float(value)


def _int(value: object) -> int:
    if isinstance(value, bool):
        raise TypeError("expected a whole number")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise TypeError("expected a whole number")


def _ms(value: object) -> int:
    n = _int(value)
    if n < 0:
        raise ValueError("negative duration")
    return n


def _outcome(value: object) -> SoloOutcome | None:
    if value is None:
        return None
    if value not in _OUTCOMES:
        raise ValueError("bad outcome")
    return cast(SoloOutcome, value)


def _round_name(value: object) -> RoundName:
    if value not in ("single", "double", "final"):
        raise ValueError("bad round")
    return value


def _load_or_none[T](fn: Callable[[Any], T], raw: object) -> T | None:
    try:
        return fn(raw)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _try[T](fn: Callable[[], T], default: T) -> T:
    try:
        return fn()
    except (KeyError, TypeError, ValueError, AttributeError):
        return default


# ---- engine ---------------------------------------------------------------------------------

Clock = Callable[[], float]


class SoloRun:
    """One solo run. Every public method settles expired deadlines first. Illegal actions raise
    ``GameError`` (user-safe message) and change nothing beyond that settle."""

    def __init__(
        self,
        game: Game,
        state: SoloState | None = None,
        *,
        settings: Mapping[str, object] | None = None,
        now: Clock = time.time,
        rng: random.Random | None = None,
    ) -> None:
        self._game = game
        self._state = state or SoloState()
        self._settings = solo_settings_from(settings or {})
        self._now = now
        self._rng = rng or random.Random()
        # A restore may have ended a clue on load (``_repair`` -> unanswered): copy it now.
        self._capture()

    @classmethod
    def new(
        cls,
        game: Game,
        *,
        settings: Mapping[str, object] | None = None,
        now: Clock = time.time,
        rng: random.Random | None = None,
    ) -> SoloRun:
        """A fresh run; refused unless the game is ready (``Game.validate()`` empty)."""
        if game.validate():
            raise GameError("that game isn't ready to play yet")
        return cls(game, SoloState(), settings=settings, now=now, rng=rng)

    @classmethod
    def restore(
        cls,
        game: Game,
        snapshot: Mapping[str, Any],
        *,
        settings: Mapping[str, object] | None = None,
        now: Clock = time.time,
        rng: random.Random | None = None,
    ) -> SoloRun:
        return cls(game, SoloState.from_dict(snapshot), settings=settings, now=now, rng=rng)

    # ---- accessors -------------------------------------------------------------------------

    @property
    def state(self) -> SoloState:
        return self._state

    @property
    def game(self) -> Game:
        return self._game

    @property
    def score(self) -> int:
        return self._state.score

    @property
    def finished(self) -> bool:
        return self._state.phase == SoloPhase.FINISHED

    @property
    def can_undo(self) -> bool:
        return bool(self._state.undo)

    def snapshot(self) -> dict[str, Any]:
        return self._state.to_dict()

    def set_content(self, game: Game) -> None:
        """Mid-run content edit: only text changes (DD placement and progress are kept)."""
        self._game = game

    def set_settings(self, settings: Mapping[str, object]) -> None:
        self._settings = solo_settings_from(settings)

    @property
    def settings(self) -> dict[str, Seconds]:
        return dict(self._settings)

    # ---- time ------------------------------------------------------------------------------

    def settle(self) -> bool:
        """Apply every expired deadline, in order, each at its own deadline. True if changed."""
        now = self._now()
        s = self._state
        changed = False
        while s.timer is not None and now >= s.timer.deadline:
            t = s.timer
            changed = True
            if t.kind == SoloTimer.READING:
                s.phase = SoloPhase.OPEN
                s.timer = self._timer(SoloTimer.BUZZ_WINDOW, "buzz_window", start=t.deadline)
            elif t.kind == SoloTimer.BUZZ_WINDOW:
                s.mark_unanswered()
                self._capture()
            else:  # answer / Final clock: time's up, the clock never grades
                s.timer = None
                s.times_up = True
        if s.buzz_locked_until is not None and now >= s.buzz_locked_until:
            s.buzz_locked_until = None
            changed = True
        return changed

    def _timer(self, kind: SoloTimer, setting: str, *, start: float) -> Timer:
        dur = float(self._settings[setting])
        return Timer(kind, start + dur, dur)

    # ---- actions ---------------------------------------------------------------------------

    def apply(self, action: Mapping[str, Any]) -> SoloBuzz | None:
        """Route a JSON action ``{"type": ..., ...}``. Returns the buzz result for ``buzz``."""
        kind = action.get("type")
        if kind not in SOLO_ACTIONS:
            raise GameError(f"unknown action {kind!r}")
        try:
            if kind == "pick":
                self.pick(
                    _round_name(action["round"]), _int(action["category"]), _int(action["row"])
                )
            elif kind == "grade":
                correct = action["correct"]
                if not isinstance(correct, bool):
                    raise TypeError("correct must be true or false")
                self.grade(correct)
            elif kind == "set_wager":
                self.set_wager(_int(action["amount"]))
            elif kind == "buzz":
                return self.buzz()
            else:
                getattr(self, str(kind))()
        except (KeyError, TypeError, ValueError) as e:
            raise GameError(f"bad {kind} arguments") from e
        return None

    def reveal_category(self) -> None:
        self.settle()
        s = self._state
        self._require(SoloPhase.REVEAL)
        s.categories_revealed += 1
        if s.categories_revealed >= NUM_CATEGORIES:
            s.phase = SoloPhase.BOARD

    def reveal_all_categories(self) -> None:
        self.settle()
        self._require(SoloPhase.REVEAL)
        self._state.categories_revealed = NUM_CATEGORIES
        self._state.phase = SoloPhase.BOARD

    def pick(self, round_name: RoundName, category: int, row: int) -> None:
        self.settle()
        s = self._state
        if s.phase == SoloPhase.REVEAL:
            raise GameError("reveal the categories first")
        self._require(SoloPhase.BOARD)
        if round_name != s.round or s.round == "final":
            raise GameError("that clue isn't on this board")
        rid = s.round
        if not (0 <= category < NUM_CATEGORIES and 0 <= row < NUM_ROWS):
            raise GameError("no such clue")
        key = cell_key(rid, category, row)
        if key in s.played:
            raise GameError("that clue has already been played")
        if rid not in s.daily_doubles:
            s.daily_doubles[rid] = pick_daily_doubles(self._game, rid, s.played, self._rng)
        dd = key in s.daily_doubles[rid]
        s.played[key] = Cell()
        s.current = CurrentClue(round=rid, cat=category, row=row, daily_double=dd)
        s.times_up = False
        s.buzz_locked_until = None
        if dd:
            s.phase, s.timer = SoloPhase.DD_WAGER, None
            return
        text = self._game.round(rid).clue(category, row).clue
        dur = reading_seconds(text, self._settings["reading_speed"])
        s.phase = SoloPhase.READING
        s.timer = Timer(SoloTimer.READING, self._now() + dur, dur)

    def buzz(self) -> SoloBuzz:
        self.settle()
        s = self._state
        now = self._now()
        if s.phase == SoloPhase.READING:
            if s.buzz_locked_until is not None:
                return SoloBuzz.LOCKED_OUT
            s.buzz_locked_until = now + float(self._settings["early_lockout"])
            return SoloBuzz.EARLY
        if s.phase == SoloPhase.OPEN:
            if s.buzz_locked_until is not None:
                return SoloBuzz.LOCKED_OUT
            window = s.timer
            if window is not None and s.current is not None:
                opened = window.deadline - window.duration
                ms = max(0, round((now - opened) * 1000))
                s.current.buzz_ms = ms
                s.played.setdefault(s.current.key, Cell()).buzz_ms = ms
            s.phase = SoloPhase.ANSWERING
            s.timer = self._timer(SoloTimer.ANSWER, "answer", start=now)
            return SoloBuzz.WON
        if (
            s.phase == SoloPhase.REVEALED
            and s.current is not None
            and s.current.outcome == "unanswered"
        ):
            return SoloBuzz.TOO_LATE
        raise GameError("nothing to buzz for")

    def skip(self) -> None:
        """ "Skip to answer": end the clue now exactly as if the buzz window ran out with no
        buzz (reading or open, regular clue only). Like that timeout it isn't undoable."""
        self.settle()
        if self._state.phase not in (SoloPhase.READING, SoloPhase.OPEN):
            raise GameError("nothing to skip right now")
        self._state.mark_unanswered()
        self._capture()

    def set_wager(self, amount: int) -> None:
        self.settle()
        s = self._state
        if s.phase == SoloPhase.DD_WAGER:
            lo, hi = self.wager_limits()
            if not lo <= amount <= hi:
                raise GameError(f"wager must be ${lo:,} to ${hi:,}")
            assert s.current is not None
            s.current.wager = amount
            s.phase = SoloPhase.DD_ANSWERING
            s.timer = self._timer(SoloTimer.ANSWER, "answer", start=self._now())
            return
        if s.phase == SoloPhase.FINAL_WAGER:
            lo, hi = self.wager_limits()
            if not lo <= amount <= hi:
                raise GameError(f"wager must be ${lo:,} to ${hi:,}")
            s.final_wager = amount
            s.times_up = False
            s.phase = SoloPhase.FINAL_ANSWERING
            s.timer = self._timer(SoloTimer.FINAL, "final", start=self._now())
            return
        raise GameError("no wager to make right now")

    def wager_limits(self) -> tuple[int, int]:
        """(min, max) wager for the current Daily Double or Final."""
        s = self._state
        if s.round == "final":
            return 0, max(0, s.score)
        return MIN_DD_WAGER, max(s.score, top_value(s.round))

    def reveal(self) -> None:
        self.settle()
        s = self._state
        if s.phase in (SoloPhase.ANSWERING, SoloPhase.DD_ANSWERING):
            assert s.current is not None
            s.current.revealed = True
            s.timer = None
            s.phase = SoloPhase.REVEALED
            self._capture()
            return
        if s.phase == SoloPhase.FINAL_ANSWERING:
            s.timer = None
            s.phase = SoloPhase.FINAL_REVEALED
            self._capture()
            return
        raise GameError("nothing to reveal right now")

    def grade(self, correct: bool) -> None:
        self.settle()
        s = self._state
        outcome: SoloOutcome = "correct" if correct else "wrong"
        if s.phase == SoloPhase.REVEALED:
            cur = s.current
            assert cur is not None
            if cur.outcome is not None:
                raise GameError("already graded" if cur.outcome != "unanswered" else "no buzz")
            amount = cur.wager if cur.daily_double and cur.wager is not None else cur.value
            delta = amount if correct else -amount
            cur.outcome = outcome
            cell = s.played.setdefault(cur.key, Cell())
            cell.outcome, cell.delta = outcome, delta
            s.score += delta
            s.undo.append(GradeRecord(cur.key, delta, outcome))
            return
        if s.phase == SoloPhase.FINAL_REVEALED:
            wager = s.final_wager or 0
            delta = wager if correct else -wager
            s.final_outcome = outcome
            s.score += delta
            s.undo.append(GradeRecord(FINAL_KEY, delta, outcome))
            s.phase = SoloPhase.FINISHED
            return
        raise GameError("reveal the response first")

    def back_to_board(self) -> None:
        self.settle()
        s = self._state
        self._require(SoloPhase.REVEALED)
        assert s.current is not None
        if s.current.outcome is None:
            raise GameError("grade it first: Right or Wrong")
        s.current = None
        s.timer = None
        s.times_up = False
        s.buzz_locked_until = None
        s.phase = SoloPhase.BOARD
        rid = s.round
        if rid != "final" and all(
            cell_key(rid, c, r) in s.played for c in range(NUM_CATEGORIES) for r in range(NUM_ROWS)
        ):
            self._advance_round()

    def end_round(self) -> None:
        self.settle()
        self._require(SoloPhase.REVEAL, SoloPhase.BOARD)
        self._advance_round()

    def undo(self) -> None:
        """Reverse the latest grade (see module docstring)."""
        self.settle()
        s = self._state
        if not s.undo:
            raise GameError("nothing to undo")
        rec = s.undo.pop()
        s.score -= rec.delta
        if rec.key == FINAL_KEY:
            s.final_outcome = None
            if s.phase == SoloPhase.FINISHED:
                s.phase = SoloPhase.FINAL_REVEALED
        else:
            cell = s.played.setdefault(rec.key, Cell())
            cell.outcome, cell.delta = None, 0  # stays played; copy / buzz time kept
            cur = s.current
            if cur is not None and cur.key == rec.key and s.phase == SoloPhase.REVEALED:
                cur.outcome = None
        self._clamp_wagers()

    # ---- internals -------------------------------------------------------------------------

    def _capture(self) -> None:
        """Copy the clue just revealed into its record (see module docstring)."""
        s = self._state
        if s.round == "final":
            if s.phase in (SoloPhase.FINAL_REVEALED, SoloPhase.FINISHED) and s.final_copy is None:
                s.final_copy = self._live_copy("final", 0, 0)
            return
        cur = s.current
        if cur is None or not cur.revealed:
            return
        cell = s.played.setdefault(cur.key, Cell())
        if cell.copy is None:
            cell.copy = self._live_copy(cur.round, cur.cat, cur.row)
        if cur.buzz_ms is not None:
            cell.buzz_ms = cur.buzz_ms
        if cur.daily_double:
            cell.wager = cur.wager

    def _live_copy(self, round_name: RoundName, cat: int, row: int) -> ClueCopy:
        if round_name == "final":
            fin = self._game.final
            return ClueCopy(fin.category, "", fin.clue, fin.response, fin.note)
        category = self._game.round(round_name).categories[cat]
        clue = category.clues[row]
        return ClueCopy(category.title, category.intro, clue.clue, clue.response, clue.note)

    def revealed_clue(self, round_name: RoundName, cat: int, row: int) -> dict[str, Any] | None:
        """A clue already revealed in this run, as a rating snapshot needs it (``None`` if it
        hasn't been revealed): ``round, cat, row, category_title, category_intro, value,
        daily_double, wager, clue, response, note, outcome, buzz_ms``. Text comes from the run's
        copy; an old snapshot without one falls back to live content. ``outcome`` uses the
        engine's words (``correct``/``wrong``/``unanswered``/``None``; ``RATING_OUTCOMES`` maps
        them). The Final is ``("final", 0, 0)`` with ``value`` None and ``buzz_ms`` None."""
        s = self._state
        if round_name == "final":
            if (cat, row) != (0, 0) or s.round != "final":
                return None
            if s.phase not in (SoloPhase.FINAL_REVEALED, SoloPhase.FINISHED):
                return None
            copy = s.final_copy or self._live_copy("final", 0, 0)
            return {
                "round": "final",
                "cat": 0,
                "row": 0,
                **copy.to_dict(),
                "value": None,
                "daily_double": False,
                "wager": s.final_wager,
                "outcome": s.final_outcome,
                "buzz_ms": None,
            }
        if not (0 <= cat < NUM_CATEGORIES and 0 <= row < NUM_ROWS):
            return None
        key = cell_key(round_name, cat, row)
        cell = s.played.get(key)
        if cell is None:
            return None
        cur = s.current if s.current is not None and s.current.key == key else None
        if cur is not None and not cur.revealed:
            return None  # picked, response not shown yet
        if cur is None and cell.copy is None and cell.outcome is None:
            return None  # no proof it was ever revealed (e.g. a clue dropped by _repair)
        copy = cell.copy or self._live_copy(round_name, cat, row)
        dd = key in s.daily_doubles.get(round_name, [])
        wager = cell.wager
        if cur is not None and cur.daily_double:
            wager = cur.wager
        if dd and wager is None and cell.delta:
            wager = abs(cell.delta)  # old snapshot: the graded delta is the wager
        return {
            "round": round_name,
            "cat": cat,
            "row": row,
            **copy.to_dict(),
            "value": clue_value(round_name, row),
            "daily_double": dd,
            "wager": wager if dd else None,
            "outcome": cell.outcome,
            "buzz_ms": None if dd else cell.buzz_ms,
        }

    def _require(self, *phases: SoloPhase) -> None:
        if self._state.phase not in phases:
            raise GameError("not allowed right now")

    def _advance_round(self) -> None:
        s = self._state
        s.current, s.timer, s.times_up, s.buzz_locked_until = None, None, False, None
        if s.round == "single":
            s.round = "double"
            s.categories_revealed = 0
            s.phase = SoloPhase.REVEAL
        else:
            s.round = "final"
            s.phase = SoloPhase.FINAL_WAGER

    def _clamp_wagers(self) -> None:
        """An undo lowered the score: keep a pending wager inside its new limit."""
        s = self._state
        if s.round == "final":
            if s.final_wager is not None and s.phase != SoloPhase.FINISHED:
                s.final_wager = min(s.final_wager, max(0, s.score))
        elif s.current is not None and s.current.wager is not None and s.current.outcome is None:
            s.current.wager = min(s.current.wager, self.wager_limits()[1])

    # ---- projection ------------------------------------------------------------------------

    def counts(self) -> dict[str, int]:
        s = self._state
        out = {"right": 0, "wrong": 0, "unanswered": 0}
        names = {"correct": "right", "wrong": "wrong", "unanswered": "unanswered"}
        outcomes = [c.outcome for c in s.played.values()] + [s.final_outcome]
        for o in outcomes:
            if o is not None:
                out[names[o]] += 1
        return out

    def view(self) -> dict[str, Any]:
        """What the solo page renders. Responses/notes only once revealed in this run."""
        s = self._state
        g = self._game
        out: dict[str, Any] = {
            "v": SOLO_SNAPSHOT_VERSION,
            "phase": str(s.phase),
            "round": s.round,
            "score": s.score,
            "server_time": self._now(),
            "can_undo": self.can_undo,
            "settings": self.settings,
            "theme": expand_theme(g.theme),
            "board": None,
            "reveal": None,
            "current": None,
            "timer": None,
            "buzz_locked_until": s.buzz_locked_until,
            "times_up": s.times_up,
            "wager": None,
            "final": None,
            "results": None,
            "counts": self.counts(),
        }
        if s.timer is not None:
            out["timer"] = {
                "kind": str(s.timer.kind),
                "deadline": s.timer.deadline,
                "duration": s.timer.duration,
                "remaining": max(0.0, s.timer.deadline - self._now()),
            }
        if s.phase in (SoloPhase.DD_WAGER, SoloPhase.FINAL_WAGER):
            lo, hi = self.wager_limits()
            out["wager"] = {"min": lo, "max": hi}
        if s.round != "final":
            out["board"] = self._board_view(s.round)
            out["reveal"] = self._reveal_view(s.round)
            if s.current is not None:
                out["current"] = self._current_view(s.current)
        else:
            fin = g.final
            shown = s.phase in (SoloPhase.FINAL_REVEALED, SoloPhase.FINISHED)
            out["final"] = {
                "category": fin.category,
                "wager": s.final_wager,
                "clue": fin.clue if s.phase != SoloPhase.FINAL_WAGER else None,
                "response": fin.response if shown else None,
                "note": fin.note if shown else None,
                "outcome": s.final_outcome,
            }
        if s.phase == SoloPhase.FINISHED:
            out["results"] = {"score": s.score, **self.counts()}
        return out

    def _board_view(self, rid: RoundId) -> dict[str, Any]:
        s = self._state
        rnd = self._game.round(rid)
        cats = []
        for ci, cat in enumerate(rnd.categories):
            cells = []
            for ri in range(NUM_ROWS):
                cell = s.played.get(cell_key(rid, ci, ri))
                cells.append(
                    {
                        "value": clue_value(rid, ri),
                        "played": cell is not None,
                        "outcome": None if cell is None else cell.outcome,
                    }
                )
            title = cat.title if ci < s.categories_revealed else None
            cats.append({"title": title, "cells": cells})
        return {"round": rid, "categories": cats}

    def _reveal_view(self, rid: RoundId) -> dict[str, Any] | None:
        """The reveal card: up while revealing, then until the round's first pick."""
        s = self._state
        if s.phase not in (SoloPhase.REVEAL, SoloPhase.BOARD):
            return None
        if any(k.startswith(f"{rid}:") for k in s.played):
            return None
        n = s.categories_revealed
        last = n - 1 if n > 0 else None
        cats = self._game.round(rid).categories
        return {
            "revealed": n,
            "next": n if n < NUM_CATEGORIES else None,
            "last": last,
            "last_title": None if last is None else cats[last].title,
            "intro": None if last is None else (cats[last].intro.strip() or None),
        }

    def _current_view(self, cur: CurrentClue) -> dict[str, Any]:
        s = self._state
        cat = self._game.round(cur.round).categories[cur.cat]
        clue = cat.clues[cur.row]
        show_clue = not (cur.daily_double and s.phase == SoloPhase.DD_WAGER)
        return {
            "round": cur.round,
            "category": cur.cat,
            "row": cur.row,
            "category_title": cat.title,
            "value": cur.value,
            "daily_double": cur.daily_double,
            "wager": cur.wager,
            "clue": clue.clue if show_clue else None,
            "revealed": cur.revealed,
            "outcome": cur.outcome,
            "response": clue.response if cur.revealed else None,
            "note": clue.note if cur.revealed else None,
        }
