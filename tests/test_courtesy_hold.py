"""Courtesy hold: the sole big leader's buzzers open a moment late (engine side)."""

from __future__ import annotations

import logging
import random

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import BuzzResult, GameEngine, Phase
from tests.helpers import clear_round, open_clue, reveal_all
from tests.test_tiebreaker import to_open, to_standings


def lead(engine: GameEngine, amount: int, delay: float = 1.0) -> None:
    """Left leads by ``amount`` over the others, hold delay on."""
    engine.adjust_score("left", amount)
    engine.set_setting("level_delay", delay)


def test_off_by_default(engine: GameEngine) -> None:
    engine.adjust_score("left", 5000)
    open_clue(engine)
    assert engine.state.current is not None
    assert engine.state.current.held_team is None
    assert engine.buzz("left", "d1") == BuzzResult.WON


def test_leader_held_then_wins_after_delay(engine: GameEngine, sched: ManualScheduler) -> None:
    lead(engine, 3000)
    open_clue(engine)
    assert engine.buzz("left", "d1") == BuzzResult.HELD
    assert engine.device_locked_until("d1") == 0.0
    assert engine.state.phase == Phase.OPEN
    assert engine.hold_deadline() == sched.now() + 1.0
    sched.advance(1.0)
    assert engine.buzz("left", "d1") == BuzzResult.WON


def test_held_buzz_changes_nothing(engine: GameEngine) -> None:
    lead(engine, 3000)
    open_clue(engine)
    seq = engine.state.seq
    engine.buzz("left", "d1")
    assert engine.state.seq == seq


def test_others_buzz_during_hold(engine: GameEngine) -> None:
    lead(engine, 3000)
    open_clue(engine)
    assert engine.buzz("center", "d2") == BuzzResult.WON
    assert engine.buzz("left", "d1") == BuzzResult.TOO_LATE
    assert engine.state.current is not None
    assert engine.state.current.held_team is None
    assert engine.hold_deadline() is None


def test_threshold_edges(engine: GameEngine) -> None:
    lead(engine, 2999)
    open_clue(engine)
    assert engine.buzz("left", "d1") == BuzzResult.WON
    engine.kill_clue()
    engine.back_to_board()
    engine.adjust_score("left", 1)
    open_clue(engine, 0, 1)
    assert engine.buzz("left", "d1") == BuzzResult.HELD


def test_tie_for_first_not_held(engine: GameEngine) -> None:
    engine.adjust_score("left", 4000)
    engine.adjust_score("center", 4000)
    engine.set_setting("level_delay", 1.0)
    open_clue(engine)
    assert engine.held_team() is None
    assert engine.buzz("left", "d1") == BuzzResult.WON


def test_double_round_same_threshold(engine: GameEngine) -> None:
    clear_round(engine)
    assert engine.state.round == "double"
    lead(engine, 2999)
    open_clue(engine)
    assert engine.held_team() is None
    engine.kill_clue()
    engine.back_to_board()
    engine.adjust_score("left", 1)
    open_clue(engine, 0, 1)
    assert engine.held_team() == "left"


def test_margin_not_absolute(engine: GameEngine) -> None:
    engine.adjust_score("center", -3000)
    engine.adjust_score("right", -4000)
    engine.set_setting("level_delay", 1.0)
    open_clue(engine)
    assert engine.held_team() == "left"


def test_reopen_after_wrong_rehold(engine: GameEngine, sched: ManualScheduler) -> None:
    lead(engine, 3000)
    open_clue(engine)
    assert engine.buzz("center", "d2") == BuzzResult.WON
    engine.judge(False)  # center -200, left still leads by >= 3000
    assert engine.state.phase == Phase.OPEN
    assert engine.buzz("left", "d1") == BuzzResult.HELD
    sched.advance(1.0)
    assert engine.buzz("left", "d1") == BuzzResult.WON


def test_only_unlocked_team_not_held(engine: GameEngine) -> None:
    lead(engine, 3000)
    open_clue(engine)
    engine.buzz("center", "d2")
    engine.judge(False)
    engine.buzz("right", "d3")
    engine.judge(False)
    assert engine.held_team() is None
    assert engine.buzz("left", "d1") == BuzzResult.WON


def test_undo_correct_reopen_reevaluates(engine: GameEngine) -> None:
    engine.adjust_score("left", 3000)
    engine.set_setting("level_delay", 1.0)
    open_clue(engine)
    engine.buzz("center", "d2")
    engine.judge(True)  # center +200: left leads by 2800, back to board
    engine.undo()  # center locked out, scores restored, reopened
    cur = engine.state.current
    assert cur is not None
    assert engine.state.phase == Phase.OPEN
    assert cur.locked_teams == ["center"]
    assert cur.held_team == "left"
    assert engine.buzz("left", "d1") == BuzzResult.HELD


def test_not_on_daily_double_or_tiebreaker(engine: GameEngine) -> None:
    from tests.helpers import SINGLE_DD

    lead(engine, 5000)
    reveal_all(engine)
    engine.set_control("left")
    engine.pick_clue(*SINGLE_DD)
    cur = engine.state.current
    assert cur is not None and cur.daily_double
    assert engine.held_team() is None
    assert cur.held_team is None


def test_restore_restarts_hold(game: Game, sched: ManualScheduler) -> None:
    e1 = GameEngine(game, sched, rng=random.Random(7))
    e1.set_control("left")
    e1.reveal_all_categories()
    lead(e1, 3000)
    open_clue(e1)
    sched.advance(0.6)
    sched2 = ManualScheduler()
    e2 = GameEngine.restore(game, sched2, e1.snapshot())
    assert e2.hold_deadline() == sched2.now() + 1.0
    assert e2.buzz("left", "d1") == BuzzResult.HELD


def test_old_snapshot_loads_no_hold(engine: GameEngine, game: Game) -> None:
    open_clue(engine)
    snap = engine.snapshot()
    snap["current"].pop("held_team")
    snap["current"].pop("hold_seconds")
    cur = GameEngine.restore(game, ManualScheduler(), snap).state.current
    assert cur is not None
    assert (cur.held_team, cur.hold_seconds) == (None, 0.0)


def test_reading_early_buzz_still_locks_leader(engine: GameEngine) -> None:
    lead(engine, 5000)
    reveal_all(engine)
    engine.pick_clue(0, 0)
    assert engine.buzz("left", "d1") == BuzzResult.EARLY
    assert engine.device_locked_until("d1") > 0.0


def test_tiebreaker_buzz_never_held(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.set_setting("level_delay", 2.0)
    to_standings(engine, sched, {"left": 5000, "center": 5000})  # right $0: 5,000 behind
    to_open(engine)
    assert engine.state.current is None
    assert engine.hold_deadline() is None
    assert engine.buzz("left", "d1") == BuzzResult.WON


def test_undo_correct_of_leader_locks_and_reopens_unheld(engine: GameEngine) -> None:
    lead(engine, 3000)
    open_clue(engine)
    engine.set_setting("level_delay", 1.0)
    # the leader can't buzz during the hold, so let it in after, then undo its Correct
    engine.adjust_score("center", 4000)  # center now leads left by 1,000: nobody qualifies
    assert engine.held_team() is None
    engine.buzz("center", "d2")
    engine.judge(True)
    engine.undo()
    cur = engine.state.current
    assert cur is not None and "center" in cur.locked_teams
    assert engine.held_team() is None
    assert cur.held_team is None


def test_projection_hold_null_when_off(engine: GameEngine) -> None:
    engine.adjust_score("left", 3000)
    open_clue(engine)
    assert engine.projection("host")["hold"] is None
    assert engine.projection("public", "left")["hold"] is None


def test_projection_hold_public_and_host(engine: GameEngine) -> None:
    lead(engine, 3000)
    reveal_all(engine)
    engine.pick_clue(0, 0)
    assert engine.projection("host")["hold"] is None  # reading
    engine.open_buzzers()
    for view in (engine.projection("host"), engine.projection("public", None)):
        assert view["hold"] == {
            "team": "left",
            "duration": 1.0,
            "deadline": engine.hold_deadline(),
            "remaining": 1.0,
        }
    assert engine.buzz("center", "d2") == BuzzResult.WON
    assert engine.projection("host")["hold"] is None


def test_log_hold_start_blocked_tap_and_win(
    engine: GameEngine, sched: ManualScheduler, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="mad_xix.engine")
    lead(engine, 3000)
    open_clue(engine)
    sched.advance(0.25)
    assert engine.buzz("left", "d1", "Sam") == BuzzResult.HELD
    sched.advance(1.0)
    assert engine.buzz("left", "d1", "Sam") == BuzzResult.WON
    lines = [r.getMessage() for r in caplog.records if r.name == "mad_xix.engine"]
    assert lines[0] == "courtesy hold: left held 1.00s (lead $3000 over 2nd) on single:0:0"
    assert lines[1] == "courtesy hold: blocked left tap by Sam at 0.25s of 1.00s"
    assert lines[2] == "buzz won: left Sam at 1.25s after open on single:0:0 (held left 1.00s)"


def test_log_win_without_hold(
    engine: GameEngine, sched: ManualScheduler, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="mad_xix.engine")
    open_clue(engine)
    sched.advance(0.4)
    engine.buzz("center", "d2")
    lines = [r.getMessage() for r in caplog.records if r.name == "mad_xix.engine"]
    assert lines == ["buzz won: center ? at 0.40s after open on single:0:0"]
