"""Buzz order, lockouts, early-buzz penalties, clocks, rebounds and dead clues."""

from __future__ import annotations

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import BuzzResult, GameEngine, GameError, Phase, TimerKind
from tests.helpers import open_clue


def test_pick_requires_starting_team(game: Game, sched: ManualScheduler) -> None:
    e = GameEngine(game, sched)
    e.reveal_all_categories()
    with pytest.raises(GameError, match="starting team"):
        e.pick_clue(0, 0)
    e.set_control("center")
    e.pick_clue(0, 0)
    assert e.state.phase == Phase.READING


def test_cannot_pick_played_clue(engine: GameEngine) -> None:
    engine.pick_clue(0, 0)
    engine.kill_clue()
    engine.back_to_board()
    with pytest.raises(GameError, match="already been played"):
        engine.pick_clue(0, 0)


def test_pick_out_of_range(engine: GameEngine) -> None:
    with pytest.raises(GameError):
        engine.pick_clue(6, 0)
    with pytest.raises(GameError):
        engine.pick_clue(0, 5)


def test_first_buzz_wins_by_arrival_order(engine: GameEngine) -> None:
    open_clue(engine)
    assert engine.buzz("right", "r1") == BuzzResult.WON
    assert engine.buzz("left", "l1") == BuzzResult.TOO_LATE
    assert engine.buzz("center", "c1") == BuzzResult.TOO_LATE
    assert engine.state.current is not None
    assert engine.state.current.buzzed_team == "right"
    assert engine.state.phase == Phase.ANSWERING


def test_winning_team_rebuzz_is_already_in_not_too_late(engine: GameEngine) -> None:
    open_clue(engine)
    assert engine.buzz("right", "r1") == BuzzResult.WON
    assert engine.buzz("right", "r1") == BuzzResult.ALREADY_IN  # winner mashing
    assert engine.buzz("right", "r2") == BuzzResult.ALREADY_IN  # a teammate's phone
    assert engine.buzz("left", "l1") == BuzzResult.TOO_LATE


def test_early_buzz_locks_device_for_a_second_by_default(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    engine.pick_clue(0, 0)
    assert engine.buzz("left", "l1") == BuzzResult.EARLY
    engine.open_buzzers()
    sched.advance(0.1)
    assert engine.buzz("left", "l1") == BuzzResult.LOCKED_OUT
    # A teammate's other phone isn't penalized.
    assert engine.buzz("left", "l2") == BuzzResult.WON


def test_early_buzz_penalty_expires(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.pick_clue(0, 0)
    engine.buzz("center", "c1")
    sched.advance(0.99)
    engine.open_buzzers()
    assert engine.buzz("center", "c1") == BuzzResult.LOCKED_OUT
    sched.advance(0.01)
    assert engine.buzz("center", "c1") == BuzzResult.WON


def test_penalized_device_lets_other_team_win(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.pick_clue(0, 0)
    engine.buzz("left", "l1")
    engine.open_buzzers()
    assert engine.buzz("left", "l1") == BuzzResult.LOCKED_OUT
    assert engine.buzz("right", "r1") == BuzzResult.WON


def test_early_buzz_does_not_change_state(engine: GameEngine) -> None:
    engine.pick_clue(0, 0)
    seq = engine.state.seq
    engine.buzz("left", "l1")
    assert engine.state.seq == seq
    assert engine.state.phase == Phase.READING


def test_buzz_ignored_outside_clue(engine: GameEngine) -> None:
    assert engine.buzz("left", "l1") == BuzzResult.IGNORED
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(True)
    assert engine.buzz("right", "r1") == BuzzResult.IGNORED  # revealed


def test_buzz_starts_answer_clock_at_once_then_times_up(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    open_clue(engine)
    assert engine.buzz("left", "l1") == BuzzResult.WON
    assert engine.state.phase == Phase.ANSWERING
    timer = engine.state.timer
    assert timer is not None  # no lead-in: the answer clock starts with the buzz
    assert timer.kind == TimerKind.ANSWER and timer.duration == 10
    assert timer.started_at == sched.now()
    assert not engine.state.times_up
    sched.advance(9.9)
    assert not engine.state.times_up
    sched.advance(0.1)
    # Time's up only signals; it never judges.
    assert engine.state.times_up
    assert engine.state.phase == Phase.ANSWERING
    assert engine.state.timer is None
    assert engine.state.scores["left"] == 0
    engine.judge(False)
    assert engine.state.scores["left"] == -200


def test_host_can_judge_early_in_the_clock(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine, 2, 1)
    engine.buzz("center", "c1")
    sched.advance(1.0)
    engine.judge(True)
    assert engine.state.scores["center"] == 400
    assert engine.state.phase == Phase.REVEALED
    assert engine.state.timer is None
    sched.advance(60)  # stale timers must not fire into later state
    assert engine.state.phase == Phase.REVEALED


def test_correct_adds_value_and_takes_control(engine: GameEngine) -> None:
    open_clue(engine, 1, 3)
    engine.buzz("right", "r1")
    engine.judge(True)
    s = engine.state
    assert s.scores == {"left": 0, "center": 0, "right": 800}
    assert s.control == "right"
    assert s.current is not None and s.current.outcome == "correct"
    assert s.phase == Phase.REVEALED


def test_wrong_subtracts_locks_team_and_auto_reopens(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    open_clue(engine, 0, 2)
    engine.buzz("left", "l1")
    engine.judge(False)
    s = engine.state
    assert s.scores["left"] == -600
    assert s.phase == Phase.OPEN
    assert s.timer is not None and s.timer.kind == TimerKind.BUZZ_WINDOW
    assert s.current is not None and s.current.locked_teams == ["left"]
    assert engine.buzz("left", "l2") == BuzzResult.TEAM_LOCKED
    assert engine.buzz("center", "c1") == BuzzResult.WON
    engine.judge(True)
    assert s.scores["center"] == 600
    assert s.control == "center"


def test_rebound_gets_fresh_buzz_window(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine)
    sched.advance(9.0)
    engine.buzz("left", "l1")
    sched.advance(10.0)
    engine.judge(False)
    sched.advance(9.9)
    assert engine.state.phase == Phase.OPEN
    sched.advance(0.1)
    assert engine.state.phase == Phase.REVEALED
    assert engine.state.current is not None and engine.state.current.outcome == "dead"


def test_all_three_wrong_kills_clue(engine: GameEngine) -> None:
    open_clue(engine)
    for t in ("left", "center", "right"):
        assert engine.buzz(t, f"{t}1") == BuzzResult.WON
        engine.judge(False)
    s = engine.state
    assert s.phase == Phase.REVEALED
    assert s.current is not None and s.current.outcome == "dead"
    assert s.scores == {"left": -200, "center": -200, "right": -200}
    assert s.control == "left"  # unchanged


def test_no_buzz_in_buzz_window_kills_clue_control_unchanged(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    open_clue(engine)
    sched.advance(9.99)
    assert engine.state.phase == Phase.OPEN
    sched.advance(0.01)
    s = engine.state
    assert s.phase == Phase.REVEALED
    assert s.current is not None and s.current.outcome == "dead"
    assert s.control == "left"
    assert s.scores == {"left": 0, "center": 0, "right": 0}


def test_buzz_window_cancelled_by_buzz(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine)
    sched.advance(9.0)
    engine.buzz("right", "r1")
    sched.advance(2.0)  # past the original 10 s window
    assert engine.state.phase == Phase.ANSWERING


def test_judge_requires_someone_answering(engine: GameEngine) -> None:
    with pytest.raises(GameError):
        engine.judge(True)
    open_clue(engine)
    with pytest.raises(GameError):
        engine.judge(True)


def test_kill_clue_reveals_without_scoring(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("center", "c1")
    engine.kill_clue()
    s = engine.state
    assert s.phase == Phase.REVEALED
    assert s.scores["center"] == 0
    assert s.control == "left"


def test_cancel_clue_returns_it_to_board(engine: GameEngine) -> None:
    engine.pick_clue(2, 2)
    engine.cancel_clue()
    assert engine.state.phase == Phase.BOARD
    assert (2, 2) in engine.remaining_cells("single")
    engine.pick_clue(2, 2)
    engine.open_buzzers()
    with pytest.raises(GameError):
        engine.cancel_clue()


def test_back_to_board(engine: GameEngine) -> None:
    open_clue(engine)
    with pytest.raises(GameError):
        engine.back_to_board()
    engine.kill_clue()
    engine.back_to_board()
    assert engine.state.phase == Phase.BOARD
    assert engine.state.current is None


def test_every_transition_notifies_listeners(engine: GameEngine, sched: ManualScheduler) -> None:
    seen: list[int] = []
    engine.subscribe(lambda e: seen.append(e.state.seq))
    open_clue(engine)  # pick + open
    sched.advance(10)  # timer-driven transition
    assert len(seen) == 3
    assert seen == sorted(seen)
