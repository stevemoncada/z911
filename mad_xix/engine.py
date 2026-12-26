"""The authoritative Jeopardy rules state machine.

One ``GameEngine`` owns the live state of the active game. Everything that changes the game is a
method call (host actions, buzzes, wagers, Final responses) or a timer callback scheduled through
the injected ``Scheduler``. After every transition the engine bumps ``state.seq`` and calls its
listeners (the server broadcasts; ``store.ActiveGame`` writes the SQLite snapshot).
Illegal actions raise ``GameError`` and change nothing.

Server-facing API
-----------------
Call methods directly, or route a JSON message through ``apply({"type": ..., ...})``.
``HOST_COMMANDS`` / ``PLAYER_COMMANDS`` say which role may send which type; the server enforces
that (players must never reach host commands). ``buzz`` returns a ``BuzzResult`` so the server can
answer the buzzing phone directly (e.g. flash "too early").

Phases (``Phase``)::

    board (titles hidden) --reveal_category x6 | reveal_all_categories--> board (all shown)
    board -> pick_clue -> reading --open_buzzers--> open --buzz--> answering --judge--> revealed
                  \\-(DD)-> dd_wager --set_wager--> reading --open_buzzers (clock)--> answering
    answering --wrong--> open (auto-reopen for remaining teams) | revealed (all teams locked)
    open --buzz window (10 s), no buzz--> revealed (dead clue, control unchanged)
    dd_wager/reading/open/answering --kill_clue--> revealed (dead: response shown, no score change)
    dd_wager/reading/open/answering/revealed --throw_out--> revealed (thrown_out: the clue's
        judgments reversed, control back to who picked, response NOT shown publicly)
    revealed --back_to_board--> board (cleared board advances the round automatically)
    board/revealed --end_round--> next round
    final_wagers --lock_wagers--> final_locked --reveal_final_clue--> final_answering (60 s)
        --time's up--> final_reveal --show_standings--> final_standings
    final_reveal, per team (lowest score first): show_final_response --judge (ruling only)-->
        --reveal_final_wager (score applied)--> next team
    final_standings (two or more teams tied for the top score, tiebreaker clue authored)
        --play_tiebreaker--> tiebreak_category --show_tiebreaker_clue--> tiebreak_reading
        --open_buzzers--> tiebreak_open --buzz (tied teams only)--> tiebreak_answering
        --judge right--> tiebreak_done (winner)
        --judge wrong--> tiebreak_open (remaining tied teams) | tiebreak_done (still tied)
    tiebreak_open --buzz window, no buzz--> tiebreak_done (still tied)
    tiebreak_reading/open/answering --kill_clue--> tiebreak_done (still tied)
    tiebreak_category/reading --cancel_clue--> final_standings (not played; can be started again)
    tiebreak_done --show_standings--> final_standings (shows the winner; can't be replayed)

Clue content is referenced by (round, category, row) and read at projection time, so editing the
active game's text mid-game (``set_content``) never disturbs live state. Daily Double placement is
resolved once per round, at the round's first pick (authored flags, filled in randomly when fewer
than required), and stored in live state.

Category reveal
---------------
Single and Double each open with all six category titles hidden from the public view.
``LiveState.categories_revealed`` (0-6) counts the titles shown so far, left to right; the host
reveals one with ``reveal_category`` or the rest with ``reveal_all_categories``. ``pick_clue`` is
refused until all six are shown (``set_control`` still works). The count resets to 0 when a round
starts (``reset_game``, advancing to Double); a snapshot saved before this field existed loads as 6.

Timer settings
--------------
The buzz window, answer clock and Final clock (whole seconds; defaults 10 / 10 / 60) and the
early-buzz lockout (``early_lockout``: 1 s default, 0.25-3 s in 0.25 s steps) are live settings
(``LiveState.settings``, ranges in ``SETTING_LIMITS``), changed by the host with ``set_setting``
/ ``reset_settings``. A change applies to the next timer started; a running timer keeps its
duration. Settings are not game state: undo never reverts them, ``reset_game`` keeps them, and
``store.ActiveGame.switch`` carries them into the next game. A winning buzz goes straight to
``answering`` with the answer clock running (no lead-in).

Courtesy hold
-------------
``level_delay`` (0-2 s, 0 = off) and ``level_lead`` ($500-$10,000, default $3,000, the same in
both rounds) are settings too. Each time a regular clue's buzzers open (``open_buzzers`` and the
reopen after a Wrong or an undone Correct) ``held_team()`` picks the sole first-place team that
leads 2nd by at least ``level_lead`` (never when it is the only unlocked team), recorded on
``CurrentClue.held_team`` / ``hold_seconds``. Until ``hold_deadline()`` its buzzes return
``BuzzResult.HELD``: no device lockout, no state change. Never on Daily Doubles, Final or the
tiebreaker. A restore restarts the buzz window, and so the hold.

Tiebreaker
----------
One sudden-death clue (``Game.tiebreaker``), offered in ``final_standings`` when two or more
teams share the top score (any score, $0 or below included) and the clue has a clue and a
response. Only the tied teams (``TiebreakState.tied``, fixed at ``play_tiebreaker``) can buzz;
others get ``team_locked``. Buzz and answer clock work like a regular clue. Right
wins; Wrong locks that team and reopens the buzzers for the rest. **It never changes scores**:
its judgments go on the undo stack with a zero delta (``clue_key == "tiebreaker"``) and undo
follows the regular-clue rules (undoing a Right reopens the buzzers for the remaining tied teams;
undoing a Wrong puts that team back to answering with a fresh clock). While a tiebreaker phase is
up, Undo only applies to tiebreaker judgments. Kill clue (UI "End clue") ends it "still tied";
Throw out (UI "Void clue") doesn't apply (nothing to reverse). ``LiveState.tiebreak`` stays set
after ``show_standings`` (the winner shows there) and is cleared only by ``cancel_clue`` (before
buzzers open) or ``reset_game``.

Restore policy
--------------
``GameEngine.restore`` rebuilds from a snapshot. **In-flight timers restart from their full
duration** (the current setting for the buzz window, answer and Final clocks; an old snapshot's
``lead_in`` timer restores as a fresh answer clock) — a restart never kills a clue or skips a
Final response window. Early-buzz device lockouts are transient and are not persisted.
"""

from __future__ import annotations

import copy
import logging
import math
import random
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, cast

from .clock import Scheduler, TimerHandle
from .content import (
    DAILY_DOUBLE_COUNT,
    NUM_CATEGORIES,
    NUM_ROWS,
    TEAMS,
    Clue,
    Game,
    RoundId,
    TeamId,
    as_round,
    as_team,
    clue_value,
    top_value,
)

SNAPSHOT_VERSION = 1

MAX_UNDO = 50
MAX_FINAL_RESPONSE_LEN = 500
MIN_DD_WAGER = 5


class GameError(Exception):
    """An action that isn't legal right now. Message is safe to show to the sender."""


class Phase(StrEnum):
    BOARD = "board"
    DD_WAGER = "dd_wager"
    READING = "reading"
    OPEN = "open"
    ANSWERING = "answering"
    REVEALED = "revealed"
    FINAL_WAGERS = "final_wagers"
    FINAL_LOCKED = "final_locked"
    FINAL_ANSWERING = "final_answering"
    FINAL_REVEAL = "final_reveal"
    FINAL_STANDINGS = "final_standings"
    TIEBREAK_CATEGORY = "tiebreak_category"
    TIEBREAK_READING = "tiebreak_reading"
    TIEBREAK_OPEN = "tiebreak_open"
    TIEBREAK_ANSWERING = "tiebreak_answering"
    TIEBREAK_DONE = "tiebreak_done"


TIEBREAK_PHASES = frozenset(
    {
        Phase.TIEBREAK_CATEGORY,
        Phase.TIEBREAK_READING,
        Phase.TIEBREAK_OPEN,
        Phase.TIEBREAK_ANSWERING,
        Phase.TIEBREAK_DONE,
    }
)
TIEBREAK_LIVE = frozenset({Phase.TIEBREAK_READING, Phase.TIEBREAK_OPEN, Phase.TIEBREAK_ANSWERING})
log = logging.getLogger("mad_xix.engine")

TIEBREAK_KEY = "tiebreaker"  # Judgment.clue_key of tiebreaker judgments
# Final phases in which a phone can't move to another team (its team shares one wager/response box).
# Also while the tiebreaker is live, so nobody hops onto a tied team. (Teams are locked anyway once
# the game has started, see ``GameEngine.started``; these phases keep their own error message.)
FINAL_TEAM_LOCK_PHASES = frozenset(
    {
        Phase.FINAL_WAGERS,
        Phase.FINAL_LOCKED,
        Phase.FINAL_ANSWERING,
        Phase.TIEBREAK_CATEGORY,
        Phase.TIEBREAK_READING,
        Phase.TIEBREAK_OPEN,
        Phase.TIEBREAK_ANSWERING,
    }
)


class TimerKind(StrEnum):
    BUZZ_WINDOW = "buzz_window"
    ANSWER = "answer"
    FINAL = "final"


# Timer kinds that no longer exist, mapped to what an old snapshot's timer restores as.
LEGACY_TIMER_KINDS = {"lead_in": TimerKind.ANSWER}


Seconds = int | float  # a setting value: whole seconds for timers, 0.25 s steps for the lockout


@dataclass(frozen=True)
class SettingLimit:
    default: Seconds
    min: Seconds
    max: Seconds
    step: Seconds  # host stepper increment
    whole: bool = True  # whole seconds only (the timers); else any multiple of ``step``
    snap: bool = False  # a whole value must also be a multiple of ``step`` (``level_lead``)

    def to_dict(self) -> dict[str, Seconds]:
        return {"default": self.default, "min": self.min, "max": self.max, "step": self.step}

    def normalize(self, value: object) -> Seconds | None:
        """``value`` as a valid setting (int when ``whole``, else a float on the step grid),
        or None when it isn't a finite number, isn't whole / on the step, or is out of range."""
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        if not math.isfinite(value):
            return None
        out: Seconds
        if self.whole:
            if not float(value).is_integer():
                return None
            out = int(value)
            if self.snap and out % int(self.step) != 0:
                return None
        else:
            steps = value / self.step
            if abs(steps - round(steps)) > 1e-9:
                return None
            out = round(steps) * float(self.step)
        return out if self.min <= out <= self.max else None


EARLY_LOCKOUT = "early_lockout"  # setting key: seconds a phone that buzzed early is locked out
LEVEL_DELAY = "level_delay"  # setting key: courtesy hold seconds for a big leader (0 = off)
LEVEL_LEAD = "level_lead"  # setting key: dollar lead over 2nd place that triggers the hold

# Host-tunable settings: the timers (whole seconds, keyed by the timer they drive) and the
# early-buzz lockout (0.25 s steps).
SETTING_LIMITS: dict[str, SettingLimit] = {
    str(TimerKind.BUZZ_WINDOW): SettingLimit(default=10, min=3, max=30, step=1),
    str(TimerKind.ANSWER): SettingLimit(default=10, min=5, max=60, step=1),
    str(TimerKind.FINAL): SettingLimit(default=60, min=15, max=180, step=5),
    EARLY_LOCKOUT: SettingLimit(default=1.0, min=0.25, max=3.0, step=0.25, whole=False),
    LEVEL_DELAY: SettingLimit(default=0, min=0, max=2.0, step=0.25, whole=False),
    LEVEL_LEAD: SettingLimit(default=3000, min=500, max=10000, step=500, snap=True),
}


def default_settings() -> dict[str, Seconds]:
    return {k: lim.default for k, lim in SETTING_LIMITS.items()}


def _settings_from(raw: object) -> dict[str, Seconds]:
    """Settings from a snapshot: missing or invalid values fall back to the default."""
    out = default_settings()
    if isinstance(raw, Mapping):
        for k, lim in SETTING_LIMITS.items():
            v = lim.normalize(raw.get(k))
            if v is not None:
                out[k] = v
    return out


class BuzzResult(StrEnum):
    WON = "won"  # this team has the clue
    EARLY = "early"  # buzzed before buzzers opened: device locked out (``early_lockout`` s)
    LOCKED_OUT = "locked_out"  # device still inside its early-buzz penalty
    TEAM_LOCKED = "team_locked"  # team already answered wrong on this clue
    TOO_LATE = "too_late"  # another team already won the buzz
    ALREADY_IN = "already_in"  # your own team already has the clue
    HELD = "held"  # courtesy hold: your team's buzzers open a moment later (no lockout)
    IGNORED = "ignored"  # nothing to buzz for (board, Daily Double, Final, ...)


RoundName = Literal["single", "double", "final"]
Outcome = Literal["correct", "wrong", "dead", "thrown_out"]
UndoKind = Literal["judge", "throw_out", "final_ruling"]
TiebreakOutcome = Literal["won", "still_tied"]


# --------------------------------------------------------------------------------------------
# Live state (plain data; serialized as the SQLite snapshot)
# --------------------------------------------------------------------------------------------


def cell_key(round_id: RoundId, cat: int, row: int) -> str:
    return f"{round_id}:{cat}:{row}"


def pick_daily_doubles(
    game: Game, rid: RoundId, played: Collection[str], rng: random.Random
) -> list[str]:
    """Daily Double cell keys for ``rid``: the authored flags (at most ``DAILY_DOUBLE_COUNT``),
    topped up at random from unplayed cells, never two in one category when avoidable. Shared
    by the party engine and ``mad_xix.solo``."""
    want = DAILY_DOUBLE_COUNT[rid]
    chosen = [cell_key(rid, c, r) for c, r in game.round(rid).daily_double_cells()]
    chosen = chosen[:want] if len(chosen) > want else chosen
    if len(chosen) < want:
        used_cats = {k.split(":")[1] for k in chosen}
        pool = [
            cell_key(rid, c, r)
            for c in range(NUM_CATEGORIES)
            for r in range(NUM_ROWS)
            if cell_key(rid, c, r) not in chosen and cell_key(rid, c, r) not in played
        ]
        # Show convention: two DDs never share a category (when there's room to avoid it).
        preferred = [k for k in pool if k.split(":")[1] not in used_cats]
        while len(chosen) < want and (preferred or pool):
            k = rng.choice(preferred or pool)
            chosen.append(k)
            pool.remove(k)
            cat = k.split(":")[1]
            preferred = [p for p in preferred if p.split(":")[1] != cat]
    return chosen


@dataclass
class CurrentClue:
    round: RoundId
    cat: int
    row: int
    daily_double: bool = False
    wager: int | None = None
    locked_teams: list[TeamId] = field(default_factory=list)
    buzzed_team: TeamId | None = None
    buzzed_player: str | None = None  # name the buzzing phone joined with; clears with buzzed_team
    outcome: Outcome | None = None
    # Who had control when the clue was picked (Throw out restores it). None in snapshots that
    # predate it: throw_out then falls back to the first judgment's prev_control.
    control_at_pick: TeamId | None = None
    # Courtesy hold, set at each regular buzzer open: the team held back and for how long
    # (0 = no hold). Cleared when the clue goes to answering or ends.
    held_team: TeamId | None = None
    hold_seconds: float = 0.0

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
            "locked_teams": list(self.locked_teams),
            "buzzed_team": self.buzzed_team,
            "buzzed_player": self.buzzed_player,
            "outcome": self.outcome,
            "control_at_pick": self.control_at_pick,
            "held_team": self.held_team,
            "hold_seconds": self.hold_seconds,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CurrentClue:
        return cls(
            round=as_round(d["round"]),
            cat=int(d["cat"]),
            row=int(d["row"]),
            daily_double=bool(d.get("daily_double", False)),
            wager=None if d.get("wager") is None else int(d["wager"]),
            locked_teams=[as_team(t) for t in d.get("locked_teams", [])],
            buzzed_team=None if d.get("buzzed_team") is None else as_team(d["buzzed_team"]),
            buzzed_player=None if d.get("buzzed_player") is None else str(d["buzzed_player"]),
            outcome=cast("Outcome | None", d.get("outcome")),
            control_at_pick=(
                None if d.get("control_at_pick") is None else as_team(d["control_at_pick"])
            ),
            held_team=None if d.get("held_team") is None else as_team(d["held_team"]),
            hold_seconds=float(d.get("hold_seconds") or 0.0),
        )


@dataclass
class TimerState:
    kind: TimerKind
    duration: float
    started_at: float

    @property
    def deadline(self) -> float:
        return self.started_at + self.duration

    def to_dict(self) -> dict[str, Any]:
        return {"kind": str(self.kind), "duration": self.duration, "started_at": self.started_at}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> TimerState:
        kind = LEGACY_TIMER_KINDS.get(d["kind"]) or TimerKind(d["kind"])
        return cls(kind, float(d["duration"]), float(d["started_at"]))


@dataclass
class FinalState:
    eligible: list[TeamId]
    wagers: dict[TeamId, int] = field(default_factory=dict)
    responses: dict[TeamId, str] = field(default_factory=dict)
    order: list[TeamId] = field(default_factory=list)  # reveal order, set at final_reveal
    reveal_index: int = 0
    shown: bool = False  # current reveal team's response is on the Board
    # Current reveal team's Right/Wrong (step 2), before its wager is shown and scored (step 3).
    ruling: bool | None = None
    results: dict[TeamId, bool] = field(default_factory=dict)  # scored teams -> correct

    @property
    def current_team(self) -> TeamId | None:
        return self.order[self.reveal_index] if self.reveal_index < len(self.order) else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "eligible": list(self.eligible),
            "wagers": dict(self.wagers),
            "responses": dict(self.responses),
            "order": list(self.order),
            "reveal_index": self.reveal_index,
            "shown": self.shown,
            "ruling": self.ruling,
            "results": dict(self.results),
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> FinalState:
        return cls(
            eligible=[as_team(t) for t in d.get("eligible", [])],
            wagers={as_team(t): int(v) for t, v in d.get("wagers", {}).items()},
            responses={as_team(t): str(v) for t, v in d.get("responses", {}).items()},
            order=[as_team(t) for t in d.get("order", [])],
            reveal_index=int(d.get("reveal_index", 0)),
            shown=bool(d.get("shown", False)),
            ruling=None if d.get("ruling") is None else bool(d["ruling"]),
            results={as_team(t): bool(v) for t, v in d.get("results", {}).items()},
        )


@dataclass
class TiebreakState:
    """The tiebreaker clue in play (or played). ``tied`` is fixed when it starts."""

    tied: list[TeamId]
    locked_teams: list[TeamId] = field(default_factory=list)
    buzzed_team: TeamId | None = None
    buzzed_player: str | None = None
    outcome: TiebreakOutcome | None = None
    winner: TeamId | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tied": list(self.tied),
            "locked_teams": list(self.locked_teams),
            "buzzed_team": self.buzzed_team,
            "buzzed_player": self.buzzed_player,
            "outcome": self.outcome,
            "winner": self.winner,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> TiebreakState:
        outcome = d.get("outcome")
        if outcome not in (None, "won", "still_tied"):
            raise ValueError(f"bad tiebreak outcome {outcome!r}")
        bt, w = d.get("buzzed_team"), d.get("winner")
        return cls(
            tied=[as_team(t) for t in d.get("tied", [])],
            locked_teams=[as_team(t) for t in d.get("locked_teams", [])],
            buzzed_team=None if bt is None else as_team(bt),
            buzzed_player=None if d.get("buzzed_player") is None else str(d["buzzed_player"]),
            outcome=cast("TiebreakOutcome | None", outcome),
            winner=None if w is None else as_team(w),
        )


@dataclass
class Judgment:
    """Undo record for one judgment, or (``kind == "throw_out"``) for a Throw out.

    A throw-out record holds the judgments it removed from the stack (``removed``, oldest first)
    so undoing it can put them back; its ``team`` is the control it restored (the control at pick)
    and its ``delta`` is 0 (each removed judgment keeps its own delta).

    A ``final_ruling`` record is the Final reveal's step 2 (Right/Wrong, no score change yet,
    ``delta`` 0); the step-3 ``reveal_final_wager`` pushes an ordinary ``judge`` record."""

    team: TeamId | None
    delta: int
    control_changed: bool
    prev_control: TeamId | None
    clue_key: str  # cell key, or "final"
    before: dict[str, Any]  # full state snapshot (without undo stack) just before judging
    # Manual score adjustments made after this judgment; re-applied if undo restores `before`.
    adjustments: dict[TeamId, int] = field(default_factory=dict)
    correct: bool = False  # judged right (judge records only)
    kind: UndoKind = "judge"
    removed: list[Judgment] = field(default_factory=list)  # throw_out only

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "team": self.team,
            "delta": self.delta,
            "control_changed": self.control_changed,
            "prev_control": self.prev_control,
            "clue_key": self.clue_key,
            "before": self.before,
            "adjustments": dict(self.adjustments),
            "correct": self.correct,
            "kind": self.kind,
        }
        if self.removed:
            d["removed"] = [j.to_dict() for j in self.removed]
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Judgment:
        pc = d.get("prev_control")
        kind = d.get("kind", "judge")
        if kind not in ("judge", "throw_out", "final_ruling"):
            raise ValueError(f"bad undo kind {kind!r}")
        delta = int(d["delta"])
        return cls(
            team=None if d.get("team") is None else as_team(d["team"]),
            delta=delta,
            control_changed=bool(d["control_changed"]),
            prev_control=None if pc is None else as_team(pc),
            clue_key=str(d["clue_key"]),
            before=dict(d["before"]),
            adjustments={as_team(t): int(v) for t, v in d.get("adjustments", {}).items()},
            # Older records lack the flag; every judged clue is worth > $0, so the sign tells.
            correct=bool(d.get("correct", delta > 0)),
            kind=cast(UndoKind, kind),
            removed=[Judgment.from_dict(j) for j in d.get("removed", [])],
        )


@dataclass
class LiveState:
    round: RoundName = "single"
    phase: Phase = Phase.BOARD
    scores: dict[TeamId, int] = field(default_factory=lambda: dict.fromkeys(TEAMS, 0))
    control: TeamId | None = None
    played: list[str] = field(default_factory=list)  # cell keys
    daily_doubles: dict[RoundId, list[str]] = field(default_factory=dict)  # resolved cell keys
    current: CurrentClue | None = None
    timer: TimerState | None = None
    times_up: bool = False  # answer clock expired (signal only; never judges)
    final: FinalState | None = None
    undo: list[Judgment] = field(default_factory=list)
    seq: int = 0
    settings: dict[str, Seconds] = field(default_factory=default_settings)  # seconds
    categories_revealed: int = 0  # titles shown so far this round (left to right)
    tiebreak: TiebreakState | None = None  # set from play_tiebreaker on

    def to_dict(self, *, include_undo: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {
            "version": SNAPSHOT_VERSION,
            "round": self.round,
            "phase": str(self.phase),
            "scores": dict(self.scores),
            "control": self.control,
            "played": list(self.played),
            "daily_doubles": {k: list(v) for k, v in self.daily_doubles.items()},
            "current": self.current.to_dict() if self.current else None,
            "timer": self.timer.to_dict() if self.timer else None,
            "times_up": self.times_up,
            "final": self.final.to_dict() if self.final else None,
            "seq": self.seq,
            "settings": dict(self.settings),
            "categories_revealed": self.categories_revealed,
            "tiebreak": self.tiebreak.to_dict() if self.tiebreak else None,
        }
        if include_undo:
            d["undo"] = [j.to_dict() for j in self.undo]
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> LiveState:
        if d.get("version", SNAPSHOT_VERSION) != SNAPSHOT_VERSION:
            raise ValueError(f"unsupported snapshot version {d.get('version')!r}")
        rnd = d.get("round", "single")
        if rnd not in ("single", "double", "final"):
            raise ValueError(f"bad round {rnd!r}")
        control = d.get("control")
        state = cls(
            round=cast(RoundName, rnd),
            phase=Phase(d.get("phase", Phase.BOARD)),
            scores={t: int(d.get("scores", {}).get(t, 0)) for t in TEAMS},
            control=None if control is None else as_team(control),
            played=[str(k) for k in d.get("played", [])],
            daily_doubles={
                as_round(k): [str(x) for x in v] for k, v in d.get("daily_doubles", {}).items()
            },
            current=CurrentClue.from_dict(d["current"]) if d.get("current") else None,
            timer=TimerState.from_dict(d["timer"]) if d.get("timer") else None,
            times_up=bool(d.get("times_up", False)),
            final=FinalState.from_dict(d["final"]) if d.get("final") else None,
            undo=[Judgment.from_dict(j) for j in d.get("undo", [])],
            seq=int(d.get("seq", 0)),
            settings=_settings_from(d.get("settings")),
            categories_revealed=min(
                NUM_CATEGORIES, max(0, int(d.get("categories_revealed", _legacy_revealed(d))))
            ),
            tiebreak=TiebreakState.from_dict(d["tiebreak"]) if d.get("tiebreak") else None,
        )
        fin = state.final
        missing = [t for t in TEAMS if fin is not None and t not in fin.eligible]
        if fin is not None and missing:
            # Older snapshots let teams at $0 or below sit out; now every team plays Final.
            # A team brought back after wagers closed plays for $0 (and is revealed last).
            fin.eligible = list(TEAMS)
            if state.phase != Phase.FINAL_WAGERS:
                for t in missing:
                    fin.wagers.setdefault(t, 0)
            if state.phase == Phase.FINAL_REVEAL:
                fin.order.extend(missing)
        return state


def _legacy_revealed(d: Mapping[str, Any]) -> int:
    """Reveal count for a snapshot that predates the category reveal.

    A game still at its untouched start (Single board, nothing played, no clue up) gets the
    reveal; anything already under way loads fully revealed so its board isn't blanked.
    """
    untouched = (
        d.get("round", "single") == "single"
        and d.get("phase", Phase.BOARD) == Phase.BOARD
        and not d.get("played")
        and not d.get("current")
    )
    return 0 if untouched else NUM_CATEGORIES


def _as_number(value: object) -> Seconds:
    """Strict finite number from a JSON value: rejects bools, strings and NaN/Infinity."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError("expected a number")
    if not math.isfinite(value):
        raise TypeError("expected a number")
    return value


def _as_int(value: object) -> int:
    """Strict int from a JSON value: rejects bools, strings, NaN/Infinity and fractions."""
    if isinstance(value, bool):
        raise TypeError("expected a whole number")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    raise TypeError("expected a whole number")


# --------------------------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------------------------

Listener = Callable[["GameEngine"], None]

HOST_COMMANDS = frozenset(
    {
        "set_control",
        "reveal_category",
        "reveal_all_categories",
        "pick_clue",
        "cancel_clue",
        "set_wager",
        "open_buzzers",
        "judge",
        "kill_clue",
        "throw_out",
        "back_to_board",
        "end_round",
        "lock_wagers",
        "reveal_final_clue",
        "show_final_response",
        "reveal_final_wager",
        "show_standings",
        "play_tiebreaker",
        "show_tiebreaker_clue",
        "adjust_score",
        "undo",
        "reset_game",
        "set_setting",
        "reset_settings",
    }
)
PLAYER_COMMANDS = frozenset({"buzz", "final_wager", "final_response"})


class GameEngine:
    def __init__(
        self,
        game: Game,
        scheduler: Scheduler,
        *,
        rng: random.Random | None = None,
        state: LiveState | None = None,
    ) -> None:
        self._game = game
        self._sched = scheduler
        self._rng = rng or random.Random()
        self._state = state or LiveState()
        self._listeners: list[Listener] = []
        self._timer_handle: TimerHandle | None = None
        self._timer_token = 0
        self._device_lockouts: dict[str, float] = {}
        if state is not None:
            self._rearm_timer()

    @classmethod
    def restore(
        cls,
        game: Game,
        scheduler: Scheduler,
        snapshot: Mapping[str, Any],
        *,
        rng: random.Random | None = None,
    ) -> GameEngine:
        """Rebuild from a ``snapshot()``. In-flight timers restart from their full duration."""
        return cls(game, scheduler, rng=rng, state=LiveState.from_dict(snapshot))

    # ---- accessors -------------------------------------------------------------------------

    @property
    def game(self) -> Game:
        return self._game

    @property
    def state(self) -> LiveState:
        """The live state. Treat as read-only; mutate only through engine methods."""
        return self._state

    @property
    def scheduler(self) -> Scheduler:
        return self._sched

    def snapshot(self) -> dict[str, Any]:
        """JSON-serializable live state (what gets persisted). Content is stored separately."""
        return self._state.to_dict()

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener(engine)`` after every transition. Returns an unsubscribe function."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def max_dd_wager(self, team: TeamId | None = None) -> int:
        s = self._state
        if s.round == "final":
            raise GameError("no Daily Doubles in Final Jeopardy")
        team = team or s.control
        score = s.scores[team] if team else 0
        return max(score, top_value(s.round))

    def remaining_cells(self, round_id: RoundId) -> list[tuple[int, int]]:
        played = set(self._state.played)
        return [
            (c, r)
            for c in range(NUM_CATEGORIES)
            for r in range(NUM_ROWS)
            if cell_key(round_id, c, r) not in played
        ]

    def current_clue_content(self) -> Clue | None:
        cur = self._state.current
        return self._game.round(cur.round).clue(cur.cat, cur.row) if cur else None

    def projection(
        self, role: Literal["host", "public"], team: TeamId | None = None
    ) -> dict[str, Any]:
        from .projections import host_view, public_view

        return host_view(self) if role == "host" else public_view(self, team)

    # ---- content ---------------------------------------------------------------------------

    def set_content(self, game: Game) -> None:
        """Swap in edited content for the same game. Live state is untouched."""
        self._game = game
        self._commit()

    def load_game(
        self,
        game: Game,
        snapshot: Mapping[str, Any] | None = None,
        *,
        settings: Mapping[str, Seconds] | None = None,
    ) -> None:
        """Switch to a different game: new content, plus its saved live state (or a fresh one).
        ``settings`` (seconds) replace the loaded state's settings when given.

        Use ``store.ActiveGame.switch`` rather than calling this directly, so persistence follows
        the new game's id (and the outgoing game's settings carry over).
        """
        self._cancel_timer()
        self._device_lockouts.clear()
        seq = self._state.seq
        self._game = game
        self._state = LiveState() if snapshot is None else LiveState.from_dict(snapshot)
        self._state.seq = max(seq, self._state.seq)
        if settings is not None:
            self._state.settings = _settings_from(settings)
        self._rearm_timer()
        self._commit()

    # ---- command routing -------------------------------------------------------------------

    def apply(self, command: Mapping[str, Any]) -> Any:
        """Route a message ``{"type": <command>, ...args}``. Authorization is the caller's job."""
        kind = command.get("type")
        a = command
        try:
            match kind:
                case "set_control":
                    return self.set_control(as_team(a["team"]))
                case "reveal_category":
                    return self.reveal_category()
                case "reveal_all_categories":
                    return self.reveal_all_categories()
                case "pick_clue":
                    return self.pick_clue(_as_int(a["cat"]), _as_int(a["row"]))
                case "cancel_clue":
                    return self.cancel_clue()
                case "set_wager":
                    return self.set_wager(_as_int(a["amount"]))
                case "open_buzzers":
                    return self.open_buzzers()
                case "judge":
                    if not isinstance(a["correct"], bool):
                        raise TypeError("correct must be true or false")
                    return self.judge(a["correct"])
                case "kill_clue":
                    return self.kill_clue()
                case "throw_out":
                    return self.throw_out()
                case "back_to_board":
                    return self.back_to_board()
                case "end_round":
                    return self.end_round()
                case "lock_wagers":
                    return self.lock_wagers()
                case "reveal_final_clue":
                    return self.reveal_final_clue()
                case "show_final_response":
                    return self.show_final_response()
                case "reveal_final_wager":
                    return self.reveal_final_wager()
                case "show_standings":
                    return self.show_standings()
                case "play_tiebreaker":
                    return self.play_tiebreaker()
                case "show_tiebreaker_clue":
                    return self.show_tiebreaker_clue()
                case "adjust_score":
                    return self.adjust_score(as_team(a["team"]), _as_int(a["delta"]))
                case "undo":
                    return self.undo()
                case "reset_game":
                    return self.reset_game()
                case "set_setting":
                    return self.set_setting(
                        str(a["key"]), _as_number(a["value"] if "value" in a else a["seconds"])
                    )
                case "reset_settings":
                    return self.reset_settings()
                case "buzz":
                    player = a.get("player")
                    return self.buzz(
                        as_team(a["team"]),
                        str(a["device"]),
                        None if player is None else str(player),
                    )
                case "final_wager":
                    amount = a["amount"]
                    return self.submit_final_wager(
                        as_team(a["team"]), None if amount is None else _as_int(amount)
                    )
                case "final_response":
                    if not isinstance(a["response"], str):
                        raise TypeError("response must be a string")
                    return self.submit_final_response(as_team(a["team"]), a["response"])
                case _:
                    raise GameError(f"unknown command {kind!r}")
        except (KeyError, TypeError, ValueError, OverflowError) as e:
            raise GameError(f"bad {kind!r} command: {e}") from e

    # ---- choosing a clue -------------------------------------------------------------------

    def set_control(self, team: TeamId) -> None:
        """Host picks who chooses (the starting team, or a correction)."""
        self._require_phase(Phase.BOARD)
        self._state.control = team
        self._commit()

    def reveal_category(self) -> None:
        """Show the next hidden category title (left to right)."""
        self._require_reveal()
        self._state.categories_revealed += 1
        self._commit()

    def reveal_all_categories(self) -> None:
        """Show every remaining category title at once."""
        self._require_reveal()
        self._state.categories_revealed = NUM_CATEGORIES
        self._commit()

    @property
    def revealing_categories(self) -> bool:
        """True while some of this round's category titles are still hidden."""
        s = self._state
        return s.round != "final" and s.categories_revealed < NUM_CATEGORIES

    def pick_clue(self, cat: int, row: int) -> None:
        s = self._state
        self._require_phase(Phase.BOARD)
        rid = self._board_round()
        if self.revealing_categories:
            raise GameError("reveal the categories first")
        if s.control is None:
            raise GameError("choose the starting team first")
        if not (0 <= cat < NUM_CATEGORIES and 0 <= row < NUM_ROWS):
            raise GameError("no such clue")
        key = cell_key(rid, cat, row)
        if key in s.played:
            raise GameError("that clue has already been played")
        self._resolve_daily_doubles(rid)
        dd = key in s.daily_doubles[rid]
        s.played.append(key)
        s.current = CurrentClue(
            round=rid, cat=cat, row=row, daily_double=dd, control_at_pick=s.control
        )
        s.times_up = False
        s.phase = Phase.DD_WAGER if dd else Phase.READING
        self._commit()

    def cancel_clue(self) -> None:
        """Undo a mis-tapped pick: the clue goes back on the board. Only before buzzers open
        (or, for a Daily Double, before its clock starts). In the tiebreaker (category or clue up,
        buzzers not yet opened) it goes back to the standings, not played."""
        s = self._state
        if s.phase in (Phase.TIEBREAK_CATEGORY, Phase.TIEBREAK_READING):
            s.tiebreak = None
            s.phase = Phase.FINAL_STANDINGS
            self._commit()
            return
        self._require_phase(Phase.READING, Phase.DD_WAGER)
        assert s.current is not None
        s.played.remove(s.current.key)
        s.current = None
        s.phase = Phase.BOARD
        self._commit()

    # ---- Daily Double ----------------------------------------------------------------------

    def set_wager(self, amount: int) -> None:
        """Host enters the Daily Double wager (can be corrected until the clock starts)."""
        s = self._state
        cur = s.current
        if cur is None or not cur.daily_double or s.phase not in (Phase.DD_WAGER, Phase.READING):
            raise GameError("no Daily Double wager to set")
        hi = self.max_dd_wager(s.control)
        if amount < MIN_DD_WAGER:
            raise GameError(f"Daily Double wager must be at least ${MIN_DD_WAGER}")
        if amount > hi:
            raise GameError(f"wager must be between ${MIN_DD_WAGER} and ${hi:,}")
        cur.wager = amount
        s.phase = Phase.READING
        self._commit()

    # ---- buzzing ---------------------------------------------------------------------------

    def open_buzzers(self) -> None:
        """Regular clue: open buzzing (buzz window). Daily Double: start the answer clock.
        Tiebreaker: open buzzing for the tied teams."""
        s = self._state
        if s.phase == Phase.TIEBREAK_READING:
            s.phase = Phase.TIEBREAK_OPEN
            self._start_timer(TimerKind.BUZZ_WINDOW)
            self._commit()
            return
        cur = s.current
        self._require_phase(Phase.READING)
        assert cur is not None
        if cur.daily_double:
            cur.buzzed_team = s.control
            s.phase = Phase.ANSWERING
            self._start_timer(TimerKind.ANSWER)
        else:
            s.phase = Phase.OPEN
            self._open_regular_window(cur)
        self._commit()

    def held_team(self) -> TeamId | None:
        """The team a courtesy hold would delay right now (None when off or no one qualifies):
        sole first place, ahead of 2nd by at least ``level_lead``, regular clue, and not the
        only team still unlocked."""
        s = self._state
        cur = s.current
        if cur is None or cur.daily_double or s.round == "final":
            return None
        if float(s.settings[LEVEL_DELAY]) <= 0:
            return None
        ranked = sorted(TEAMS, key=lambda t: s.scores[t], reverse=True)
        first, second = ranked[0], ranked[1]
        if s.scores[first] - s.scores[second] < int(s.settings[LEVEL_LEAD]):
            return None
        if first in cur.locked_teams:
            return None
        if all(t == first or t in cur.locked_teams for t in TEAMS):
            return None
        return first

    def hold_deadline(self) -> float | None:
        """When the running courtesy hold ends (None when there is none)."""
        s = self._state
        cur = s.current
        timer = s.timer
        if (
            s.phase != Phase.OPEN
            or cur is None
            or cur.held_team is None
            or cur.hold_seconds <= 0
            or timer is None
            or timer.kind != TimerKind.BUZZ_WINDOW
        ):
            return None
        return timer.started_at + cur.hold_seconds

    def _open_regular_window(self, cur: CurrentClue) -> None:
        """Open a regular clue's buzz window, deciding the courtesy hold from the scores now."""
        held = self.held_team()
        cur.held_team = held
        cur.hold_seconds = float(self._state.settings[LEVEL_DELAY]) if held is not None else 0.0
        self._start_timer(TimerKind.BUZZ_WINDOW)
        if held is not None:
            scores = sorted((self._state.scores[t] for t in TEAMS), reverse=True)
            log.info(
                "courtesy hold: %s held %.2fs (lead $%d over 2nd) on %s",
                held,
                cur.hold_seconds,
                scores[0] - scores[1],
                cur.key,
            )

    def buzz(self, team: TeamId, device: str, player: str | None = None) -> BuzzResult:
        """A phone buzzed. Arrival order at this (single-threaded) call decides; no ties.

        ``player`` is the name that phone joined with (the hub passes the validated one); the
        winner's is kept as ``buzzed_player`` for the TV and host."""
        s = self._state
        cur = s.current
        now = self._sched.now()
        if s.phase in TIEBREAK_PHASES:
            return self._tiebreak_buzz(team, device, player, now)
        if cur is None or cur.daily_double:
            return BuzzResult.IGNORED
        if s.phase == Phase.READING:
            self._device_lockouts = {d: t for d, t in self._device_lockouts.items() if t > now}
            self._device_lockouts[device] = now + self.early_lockout
            return BuzzResult.EARLY
        if s.phase == Phase.ANSWERING:
            return BuzzResult.ALREADY_IN if team == cur.buzzed_team else BuzzResult.TOO_LATE
        if s.phase != Phase.OPEN:
            return BuzzResult.IGNORED
        if team == cur.held_team and (d := self.hold_deadline()) is not None and now < d:
            if cur.hold_seconds > 0 and s.timer is not None:
                log.info(
                    "courtesy hold: blocked %s tap by %s at %.2fs of %.2fs",
                    team,
                    player or "?",
                    now - s.timer.started_at,
                    cur.hold_seconds,
                )
            return BuzzResult.HELD
        if self._device_lockouts.get(device, 0.0) > now:
            return BuzzResult.LOCKED_OUT
        if team in cur.locked_teams:
            return BuzzResult.TEAM_LOCKED
        cur.buzzed_team = team
        cur.buzzed_player = player
        if s.timer is not None:
            log.info(
                "buzz won: %s %s at %.2fs after open on %s%s",
                team,
                player or "?",
                now - s.timer.started_at,
                cur.key,
                f" (held {cur.held_team} {cur.hold_seconds:.2f}s)"
                if cur.held_team is not None
                else "",
            )
        cur.held_team = None
        cur.hold_seconds = 0.0
        s.phase = Phase.ANSWERING
        s.times_up = False
        self._start_timer(TimerKind.ANSWER)
        self._commit()
        return BuzzResult.WON

    def _tiebreak_buzz(
        self, team: TeamId, device: str, player: str | None, now: float
    ) -> BuzzResult:
        s = self._state
        tb = self._tiebreak()
        if s.phase not in TIEBREAK_LIVE:
            return BuzzResult.IGNORED
        if team not in tb.tied:
            return BuzzResult.TEAM_LOCKED
        if s.phase == Phase.TIEBREAK_READING:
            self._device_lockouts = {d: t for d, t in self._device_lockouts.items() if t > now}
            self._device_lockouts[device] = now + self.early_lockout
            return BuzzResult.EARLY
        if s.phase == Phase.TIEBREAK_ANSWERING:
            return BuzzResult.ALREADY_IN if team == tb.buzzed_team else BuzzResult.TOO_LATE
        if self._device_lockouts.get(device, 0.0) > now:
            return BuzzResult.LOCKED_OUT
        if team in tb.locked_teams:
            return BuzzResult.TEAM_LOCKED
        tb.buzzed_team = team
        tb.buzzed_player = player
        s.phase = Phase.TIEBREAK_ANSWERING
        s.times_up = False
        self._start_timer(TimerKind.ANSWER)
        self._commit()
        return BuzzResult.WON

    def device_locked_until(self, device: str) -> float:
        return self._device_lockouts.get(device, 0.0)

    # ---- judging ---------------------------------------------------------------------------

    def judge(self, correct: bool) -> None:
        """Host marks the answering team right/wrong (any time while they're answering)."""
        s = self._state
        if s.phase == Phase.FINAL_REVEAL:
            self._judge_final(correct)
            return
        if s.phase == Phase.TIEBREAK_ANSWERING:
            self._judge_tiebreak(correct)
            return
        cur = s.current
        dd_ready = (
            cur is not None
            and cur.daily_double
            and s.phase == Phase.READING
            and cur.wager is not None
        )
        if not (s.phase == Phase.ANSWERING or dd_ready) or cur is None:
            raise GameError("no one is answering")
        team = cur.buzzed_team if not cur.daily_double else s.control
        assert team is not None
        amount = cur.wager if cur.daily_double else cur.value
        assert amount is not None
        delta = amount if correct else -amount
        record = self._judgment_record(team, delta, cur.key)
        record.correct = correct

        s.scores[team] += delta
        if correct:
            record.control_changed = s.control != team
            s.control = team
            self._finish_clue("correct")
        elif cur.daily_double:
            self._finish_clue("wrong")
        else:
            cur.locked_teams.append(team)
            cur.buzzed_team = None
            cur.buzzed_player = None
            if all(t in cur.locked_teams for t in TEAMS):
                self._finish_clue("dead")
            else:
                s.phase = Phase.OPEN
                s.times_up = False
                self._open_regular_window(cur)
        self._push_undo(record)
        self._commit()

    def kill_clue(self) -> None:
        """Host gives up on the clue: reveal the response, control unchanged. In the tiebreaker
        it ends the clue "still tied"."""
        s = self._state
        if s.phase in TIEBREAK_LIVE:
            self._finish_tiebreak("still_tied")
            self._commit()
            return
        if s.phase not in (Phase.DD_WAGER, Phase.READING, Phase.OPEN, Phase.ANSWERING):
            raise GameError("no live clue to end")
        self._finish_clue("dead")
        self._commit()

    def throw_out(self) -> None:
        """Host voids the clue (bad or misread clue): every score change judged on it is reversed,
        control goes back to who had it at the pick, and the cell stays played. Manual score
        adjustments are kept. The TV says "Clue voided" without the response. Undoable."""
        s = self._state
        cur = s.current
        live = (Phase.DD_WAGER, Phase.READING, Phase.OPEN, Phase.ANSWERING, Phase.REVEALED)
        if cur is None or s.round == "final" or s.phase not in live:
            raise GameError("no clue to void")
        if cur.outcome == "thrown_out":
            raise GameError("this clue was already voided")
        n = 0
        while n < len(s.undo) and s.undo[-1 - n].clue_key == cur.key:
            n += 1
        removed = s.undo[len(s.undo) - n :]
        restore_to = cur.control_at_pick
        if restore_to is None:
            restore_to = removed[0].prev_control if removed else s.control
        record = Judgment(
            team=restore_to,
            delta=0,
            control_changed=s.control != restore_to,
            prev_control=s.control,
            clue_key=cur.key,
            before=copy.deepcopy(s.to_dict(include_undo=False)),
            kind="throw_out",
            removed=removed,
        )
        del s.undo[len(s.undo) - n :]
        for j in removed:
            if j.team is not None:
                s.scores[j.team] -= j.delta
        s.control = restore_to
        cur.buzzed_team = None
        cur.buzzed_player = None
        self._finish_clue("thrown_out")
        self._push_undo(record)
        self._commit()

    def back_to_board(self) -> None:
        s = self._state
        self._require_phase(Phase.REVEALED)
        s.current = None
        s.phase = Phase.BOARD
        rid = self._board_round()
        if not self.remaining_cells(rid):
            self._advance_round()
        self._commit()

    def end_round(self) -> None:
        s = self._state
        if s.phase not in (Phase.BOARD, Phase.REVEALED) or s.round == "final":
            raise GameError("can only end the round from the board")
        self._cancel_timer()
        s.current = None
        self._advance_round()
        self._commit()

    # ---- Final Jeopardy --------------------------------------------------------------------

    def submit_final_wager(self, team: TeamId, amount: int | None) -> None:
        """Set (or, with ``None``, clear) the team's one shared wager. Phones send it live as
        teammates type; the last write wins. A cleared wager is $0 at ``lock_wagers``."""
        s = self._state
        self._require_phase(Phase.FINAL_WAGERS)
        fin = self._final()
        if team not in fin.eligible:
            raise GameError("your team isn't playing Final Jeopardy")
        if amount is None:
            fin.wagers.pop(team, None)
        else:
            hi = max(0, s.scores[team])
            if not 0 <= amount <= hi:
                raise GameError(f"wager must be between $0 and ${hi:,}")
            fin.wagers[team] = amount
        self._commit()

    def lock_wagers(self) -> None:
        self._require_phase(Phase.FINAL_WAGERS)
        fin = self._final()
        for t in fin.eligible:
            fin.wagers.setdefault(t, 0)
        self._state.phase = Phase.FINAL_LOCKED
        self._commit()

    def reveal_final_clue(self) -> None:
        self._require_phase(Phase.FINAL_LOCKED)
        self._state.phase = Phase.FINAL_ANSWERING
        self._start_timer(TimerKind.FINAL)
        self._commit()

    def submit_final_response(self, team: TeamId, response: str) -> None:
        """Save the team's one shared response as typed so far (last write wins). Phones send it
        live, so it's kept unstripped (a trailing space mid-typing survives teammates' echoes);
        it's stripped when the Final clock runs out. Blank (or whitespace) clears it."""
        self._require_phase(Phase.FINAL_ANSWERING)
        fin = self._final()
        if team not in fin.eligible:
            raise GameError("your team isn't playing Final Jeopardy")
        text = response[:MAX_FINAL_RESPONSE_LEN]
        if text.strip():
            fin.responses[team] = text
        else:
            fin.responses.pop(team, None)
        self._commit()

    # Final reveal, per team (lowest score first): show_final_response (step 1) -> judge
    # (step 2: the ruling, ``fin.ruling``; score untouched, wager still hidden) ->
    # reveal_final_wager (step 3: wager shown, score changes, next team). Step 1 isn't undoable;
    # undoing step 3 goes back to "ruled, wager hidden", undoing step 2 back to "response shown".

    def show_final_response(self) -> None:
        """Step 1: put the current reveal team's response on the Board."""
        self._require_phase(Phase.FINAL_REVEAL)
        fin = self._final()
        if fin.current_team is None:
            raise GameError("every team has been revealed")
        fin.shown = True
        self._commit()

    def show_standings(self) -> None:
        if self._state.phase == Phase.TIEBREAK_DONE:  # back from the tiebreaker
            self._state.phase = Phase.FINAL_STANDINGS
            self._commit()
            return
        self._require_phase(Phase.FINAL_REVEAL)
        if self._final().current_team is not None:
            raise GameError("reveal, judge and show the wager of every team first")
        self._state.phase = Phase.FINAL_STANDINGS
        self._commit()

    def _judge_final(self, correct: bool) -> None:
        """Step 2: rule the current team Right/Wrong. Its wager stays hidden and no score moves
        until ``reveal_final_wager``. Undo (a ``final_ruling`` record) clears the ruling."""
        fin = self._final()
        team = fin.current_team
        if team is None:
            raise GameError("every team has been judged")
        if fin.ruling is not None:
            raise GameError("already ruled: show the wager (or Undo to change the ruling)")
        record = self._judgment_record(team, 0, "final")
        record.kind = "final_ruling"
        record.correct = correct
        fin.shown = True  # ruling an unshown response shows it too (undo hides it again)
        fin.ruling = correct
        self._push_undo(record)
        self._commit()

    def reveal_final_wager(self) -> None:
        """Step 3: show the current team's wager and apply it (+ if ruled right, - if wrong), then
        move on to the next team. Undo goes back to "ruled, wager hidden"."""
        s = self._state
        self._require_phase(Phase.FINAL_REVEAL)
        fin = self._final()
        team = fin.current_team
        if team is None:
            raise GameError("every team has been revealed")
        if fin.ruling is None:
            raise GameError("rule the response right or wrong first")
        correct = fin.ruling
        wager = fin.wagers.get(team, 0)
        delta = wager if correct else -wager
        record = self._judgment_record(team, delta, "final")
        record.correct = correct
        s.scores[team] += delta
        fin.results[team] = correct
        fin.reveal_index += 1
        fin.shown = False
        fin.ruling = None
        self._push_undo(record)
        self._commit()

    # ---- tiebreaker ------------------------------------------------------------------------

    def tied_teams(self) -> list[TeamId]:
        """Teams sharing the top score (podium order), or [] when the top score isn't shared."""
        scores = self._state.scores
        top = max(scores[t] for t in TEAMS)
        tied = [t for t in TEAMS if scores[t] == top]
        return tied if len(tied) > 1 else []

    @property
    def can_play_tiebreaker(self) -> bool:
        s = self._state
        return (
            s.phase == Phase.FINAL_STANDINGS
            and s.tiebreak is None
            and bool(self.tied_teams())
            and self._game.tiebreaker.playable
        )

    def play_tiebreaker(self) -> None:
        """From the final standings with a tie for first: put the tiebreaker category up."""
        s = self._state
        self._require_phase(Phase.FINAL_STANDINGS)
        if s.tiebreak is not None:
            raise GameError("the tiebreaker has already been played")
        tied = self.tied_teams()
        if not tied:
            raise GameError("there's no tie for first place")
        if not self._game.tiebreaker.playable:
            raise GameError("no tiebreaker clue: add one in the Clue Editor")
        s.tiebreak = TiebreakState(tied=tied)
        s.phase = Phase.TIEBREAK_CATEGORY
        s.times_up = False
        self._commit()

    def show_tiebreaker_clue(self) -> None:
        """Put the tiebreaker clue up for reading (buzzers still locked)."""
        self._require_phase(Phase.TIEBREAK_CATEGORY)
        self._state.phase = Phase.TIEBREAK_READING
        self._commit()

    def _judge_tiebreak(self, correct: bool) -> None:
        """Right: that team wins. Wrong: it's locked and the rest of the tied teams may buzz
        (none left = still tied). Never changes a score; undoable (zero-delta record)."""
        tb = self._tiebreak()
        team = tb.buzzed_team
        if team is None:
            raise GameError("no one is answering")
        record = self._judgment_record(team, 0, TIEBREAK_KEY)
        record.correct = correct
        if correct:
            tb.winner = team
            self._finish_tiebreak("won")
        else:
            self._lock_tiebreak_team(team)
        self._push_undo(record)
        self._commit()

    def _lock_tiebreak_team(self, team: TeamId) -> None:
        """``team`` is out of the tiebreaker: reopen for the rest, or end it still tied."""
        s = self._state
        tb = self._tiebreak()
        if team not in tb.locked_teams:
            tb.locked_teams.append(team)
        tb.buzzed_team = None
        tb.buzzed_player = None
        s.times_up = False
        if all(t in tb.locked_teams for t in tb.tied):
            self._finish_tiebreak("still_tied")
        else:
            s.phase = Phase.TIEBREAK_OPEN
            self._start_timer(TimerKind.BUZZ_WINDOW)

    def _finish_tiebreak(self, outcome: TiebreakOutcome) -> None:
        s = self._state
        tb = self._tiebreak()
        self._cancel_timer()
        tb.outcome = outcome
        if outcome == "still_tied":
            tb.winner = None
            tb.buzzed_team = None
            tb.buzzed_player = None
        s.phase = Phase.TIEBREAK_DONE
        s.times_up = False

    def _tiebreak(self) -> TiebreakState:
        tb = self._state.tiebreak
        if tb is None:
            raise GameError("the tiebreaker hasn't started")
        return tb

    # ---- host utilities --------------------------------------------------------------------

    def adjust_score(self, team: TeamId, delta: int) -> None:
        s = self._state
        s.scores[team] += delta
        if s.undo:
            adj = s.undo[-1].adjustments
            adj[team] = adj.get(team, 0) + delta
        self._refresh_final_eligibility()
        self._commit()

    def undo(self) -> None:
        """Undo the last judgment (or Throw out).

        Regular clue, still current: undoing a Correct takes the points back, restores control,
        locks that team out and reopens the buzzers for the rest (a fresh buzz window; the clue
        ends dead if every team is now locked). Undoing a Wrong restores the state just before it:
        that team answering again, with a fresh answer clock.
        Daily Double or Final, still current: restore the exact pre-judgment state so the host can
        re-judge (Final: undoing a wager reveal goes back to "ruled, wager hidden", undoing a
        ruling back to "response shown"). Already moved on: reverse only the score change (and
        control, if that judgment gave control and nobody has changed it since).
        A Throw out, still current: the clue comes back exactly as it was, judgments included.
        Manual adjustments made after the undone record are carried forward; settings are kept.
        """
        s = self._state
        if not s.undo:
            raise GameError("nothing to undo")
        if not self.can_undo:
            raise GameError("only tiebreaker judgments can be undone during the tiebreaker")
        rec = s.undo.pop()
        if rec.kind == "throw_out":
            s.undo.extend(rec.removed)
        if s.undo:  # later adjustments also postdate the previous judgment
            prev = s.undo[-1].adjustments
            for t, d in rec.adjustments.items():
                prev[t] = prev.get(t, 0) + d
        # The tiebreaker runs inside Final: match its records by key while it exists, and let a
        # Final record (whose snapshot predates the tiebreaker) restore the reveal exactly.
        if rec.clue_key == TIEBREAK_KEY and s.tiebreak is not None:
            self._restore_before(rec)
            if rec.correct and rec.team is not None:
                self._lock_tiebreak_team(rec.team)
            else:
                self._restart_answer_clock()
        elif self._current_clue_key() == rec.clue_key:
            self._restore_before(rec)
            cur = self._state.current
            on_regular_clue = (
                cur is not None and not cur.daily_double and self._state.round != "final"
            )
            if rec.kind == "judge" and cur is not None and on_regular_clue:
                if rec.correct:
                    self._reopen_after_undone_correct(cur, rec)
                else:
                    self._restart_answer_clock()
        elif rec.kind == "throw_out":
            for j in rec.removed:
                if j.team is not None:
                    s.scores[j.team] += j.delta
            if rec.control_changed and s.control == rec.team:
                s.control = rec.prev_control
            self._refresh_final_eligibility()
        else:
            if rec.team is not None:
                s.scores[rec.team] -= rec.delta
            if rec.control_changed and s.control == rec.team:
                s.control = rec.prev_control
            self._refresh_final_eligibility()
        self._commit()

    @property
    def started(self) -> bool:
        """A clue has been picked in this game (a played cell, a clue up, or past Single).

        False again after ``reset_game``. Cancelling the very first pick un-starts it."""
        s = self._state
        return s.round != "single" or bool(s.played) or s.current is not None

    @property
    def teams_locked(self) -> bool:
        """Phones can't switch teams: the game has started, or a Final/tiebreaker lock phase."""
        return self.started or self._state.phase in FINAL_TEAM_LOCK_PHASES

    @property
    def can_undo(self) -> bool:
        """Something to undo. While a tiebreaker phase is up, only its own judgments count."""
        s = self._state
        if not s.undo:
            return False
        return s.phase not in TIEBREAK_PHASES or s.undo[-1].clue_key == TIEBREAK_KEY

    def _restart_answer_clock(self) -> None:
        """After undoing a Wrong: the team answering again gets a fresh answer clock."""
        s = self._state
        if s.phase in (Phase.ANSWERING, Phase.TIEBREAK_ANSWERING):
            s.times_up = False
            self._start_timer(TimerKind.ANSWER)

    def _restore_before(self, rec: Judgment) -> None:
        """Put back ``rec.before`` (keeping the undo stack, seq and settings), re-apply the manual
        adjustments made since, and re-arm any in-flight timer."""
        s = self._state
        remaining, seq = s.undo, s.seq
        self._cancel_timer()
        settings = s.settings  # settings aren't game state: undo never reverts them
        self._state = LiveState.from_dict(rec.before)
        self._state.undo, self._state.seq = remaining, seq
        self._state.settings = settings
        for t, d in rec.adjustments.items():
            self._state.scores[t] += d
        self._rearm_timer()

    def _reopen_after_undone_correct(self, cur: CurrentClue, rec: Judgment) -> None:
        """A Correct was undone on a regular clue: that team is out, the others may buzz again."""
        s = self._state
        if rec.team is not None and rec.team not in cur.locked_teams:
            cur.locked_teams.append(rec.team)
        cur.buzzed_team = None
        cur.buzzed_player = None
        s.times_up = False
        if all(t in cur.locked_teams for t in TEAMS):
            self._finish_clue("dead")
        else:
            s.phase = Phase.OPEN
            self._open_regular_window(cur)

    def reset_game(self) -> None:
        """Back to a fresh Single Jeopardy board, scores zero (content and settings kept)."""
        self._cancel_timer()
        s = self._state
        self._state = LiveState(seq=s.seq, settings=dict(s.settings))
        self._device_lockouts.clear()
        self._commit()

    def set_setting(self, key: str, value: Seconds) -> None:
        """Host tunes a timer (whole seconds), the early-buzz lockout or courtesy-hold delay
        (0.25 s steps) or the hold's dollar threshold. Applies to the next timer started /
        early buzz / buzzer open."""
        lim = SETTING_LIMITS.get(key)
        if lim is None:
            raise GameError(f"unknown setting {key!r}")
        normalized = lim.normalize(value)
        if normalized is None:
            name = key.replace("_", " ")
            if lim.snap:
                raise GameError(f"{name} must be ${lim.min:,}-${lim.max:,} in ${lim.step:,} steps")
            if lim.whole:
                raise GameError(f"{name} must be {lim.min}-{lim.max} whole seconds")
            raise GameError(f"{name} must be {lim.min}-{lim.max} seconds in {lim.step} s steps")
        self._state.settings[key] = normalized
        self._commit()

    def reset_settings(self) -> None:
        """Host puts every setting (timers + early-buzz lockout) back to its default."""
        self._state.settings = default_settings()
        self._commit()

    @property
    def early_lockout(self) -> float:
        """Seconds a phone that buzzes early is locked out (host setting)."""
        return float(self._state.settings[EARLY_LOCKOUT])

    def timer_duration(self, kind: TimerKind) -> float:
        """Seconds the next timer of this kind will run for."""
        return float(self._state.settings[kind])

    # ---- internals -------------------------------------------------------------------------

    def _require_phase(self, *phases: Phase) -> None:
        if self._state.phase not in phases:
            raise GameError(f"not allowed during {self._state.phase}")

    def _require_reveal(self) -> None:
        self._require_phase(Phase.BOARD)
        self._board_round()
        if not self.revealing_categories:
            raise GameError("every category is already revealed")

    def _board_round(self) -> RoundId:
        r = self._state.round
        if r == "final":
            raise GameError("not allowed in Final Jeopardy")
        return r

    def _final(self) -> FinalState:
        fin = self._state.final
        if fin is None:
            raise GameError("Final Jeopardy hasn't started")
        return fin

    def _current_clue_key(self) -> str | None:
        s = self._state
        if s.round == "final":
            return "final"
        return s.current.key if s.current else None

    def _resolve_daily_doubles(self, rid: RoundId) -> None:
        s = self._state
        if rid in s.daily_doubles:
            return
        s.daily_doubles[rid] = pick_daily_doubles(self._game, rid, s.played, self._rng)

    def _advance_round(self) -> None:
        s = self._state
        s.times_up = False
        if s.round == "single":
            s.round = "double"
            s.phase = Phase.BOARD
            s.categories_revealed = 0
            # Lowest score picks first in Double; ties go to podium order (left first).
            s.control = min(TEAMS, key=lambda t: (s.scores[t], TEAMS.index(t)))
        else:
            s.round = "final"
            s.control = None
            # Every team plays Final whatever its score; a team at $0 or below can wager $0.
            s.final = FinalState(eligible=list(TEAMS))
            s.phase = Phase.FINAL_WAGERS

    def _refresh_final_eligibility(self) -> None:
        """Before the Final clue is shown, wager caps track the live scores: every team stays in
        (old snapshots that dropped a team get it back) and wagers are clamped to
        ``$0..max(0, score)``."""
        s = self._state
        fin = s.final
        if fin is None or s.phase not in (Phase.FINAL_WAGERS, Phase.FINAL_LOCKED):
            return
        fin.eligible = list(TEAMS)
        fin.wagers = {t: min(w, max(0, s.scores[t])) for t, w in fin.wagers.items()}
        if s.phase == Phase.FINAL_LOCKED:
            for t in fin.eligible:
                fin.wagers.setdefault(t, 0)

    def _finish_clue(self, outcome: Outcome) -> None:
        s = self._state
        self._cancel_timer()
        assert s.current is not None
        s.current.outcome = outcome
        s.current.held_team = None
        s.current.hold_seconds = 0.0
        s.phase = Phase.REVEALED
        s.times_up = False

    def _enter_final_reveal(self) -> None:
        s = self._state
        fin = self._final()
        # Whatever each team had saved when the clock ran out is its response.
        fin.responses = {t: r.strip() for t, r in fin.responses.items() if r.strip()}
        fin.order = sorted(fin.eligible, key=lambda t: (s.scores[t], TEAMS.index(t)))
        fin.reveal_index = 0
        fin.shown = False
        fin.ruling = None
        s.phase = Phase.FINAL_REVEAL

    def _judgment_record(self, team: TeamId, delta: int, clue_key: str) -> Judgment:
        s = self._state
        return Judgment(
            team=team,
            delta=delta,
            control_changed=False,
            prev_control=s.control,
            clue_key=clue_key,
            before=copy.deepcopy(s.to_dict(include_undo=False)),
        )

    def _push_undo(self, record: Judgment) -> None:
        self._state.undo.append(record)
        del self._state.undo[:-MAX_UNDO]

    # timers

    def _start_timer(self, kind: TimerKind) -> None:
        self._cancel_timer()
        duration = self.timer_duration(kind)
        self._state.timer = TimerState(kind, duration, self._sched.now())
        token = self._timer_token
        self._timer_handle = self._sched.call_later(duration, lambda: self._on_timer(token))

    def _cancel_timer(self) -> None:
        if self._timer_handle is not None:
            self._timer_handle.cancel()
            self._timer_handle = None
        self._timer_token += 1
        self._state.timer = None

    def _rearm_timer(self) -> None:
        """After restore/undo: restart any in-flight timer from its full duration."""
        timer = self._state.timer
        self._timer_handle = None
        if timer is not None:
            self._start_timer(timer.kind)

    def _on_timer(self, token: int) -> None:
        s = self._state
        if token != self._timer_token or s.timer is None:
            return  # stale (cancelled or superseded)
        kind = s.timer.kind
        self._timer_handle = None
        s.timer = None
        answering = s.phase in (Phase.ANSWERING, Phase.TIEBREAK_ANSWERING)
        if kind == TimerKind.BUZZ_WINDOW and s.phase == Phase.OPEN:
            self._finish_clue("dead")
        elif kind == TimerKind.BUZZ_WINDOW and s.phase == Phase.TIEBREAK_OPEN:
            self._finish_tiebreak("still_tied")
        elif kind == TimerKind.ANSWER and answering:
            s.times_up = True
        elif kind == TimerKind.FINAL and s.phase == Phase.FINAL_ANSWERING:
            self._enter_final_reveal()
        self._commit()

    # notification

    def _commit(self) -> None:
        self._state.seq += 1
        self._notify()

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener(self)
