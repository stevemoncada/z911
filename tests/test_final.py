"""Final Jeopardy: eligibility, wagers, 60 s clock, responses, reveal order and scoring."""

from __future__ import annotations

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.engine import GameEngine, GameError, Phase, TimerKind


def to_final(e: GameEngine, left: int, center: int, right: int) -> None:
    e.adjust_score("left", left)
    e.adjust_score("center", center)
    e.adjust_score("right", right)
    e.end_round()
    e.end_round()
    assert e.state.round == "final"


def test_every_team_plays_whatever_its_score(engine: GameEngine) -> None:
    to_final(engine, 1000, 0, -400)
    fin = engine.state.final
    assert fin is not None
    assert engine.state.phase == Phase.FINAL_WAGERS
    assert fin.eligible == ["left", "center", "right"]
    for team in ("center", "right"):  # at $0 or below: the only legal wager is $0
        with pytest.raises(GameError, match=r"between \$0 and \$0"):
            engine.submit_final_wager(team, 1)
        engine.submit_final_wager(team, 0)
    assert fin.wagers == {"center": 0, "right": 0}


def test_everyone_at_or_below_zero_still_plays_final(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    to_final(engine, 0, -200, 0)
    assert engine.state.phase == Phase.FINAL_WAGERS
    engine.lock_wagers()
    engine.reveal_final_clue()
    engine.submit_final_response("center", "What is something?")
    sched.advance(60)
    fin = engine.state.final
    assert fin is not None
    assert fin.order == ["center", "left", "right"]  # lowest first, ties in podium order
    for _ in range(3):
        engine.show_final_response()
        engine.judge(True)
        engine.reveal_final_wager()
    engine.show_standings()
    assert engine.state.scores == {"left": 0, "center": -200, "right": 0}


def test_wager_limits_and_latest_wins(engine: GameEngine) -> None:
    to_final(engine, 1000, 2000, 300)
    with pytest.raises(GameError):
        engine.submit_final_wager("left", 1001)
    with pytest.raises(GameError):
        engine.submit_final_wager("left", -1)
    engine.submit_final_wager("left", 400)
    engine.submit_final_wager("left", 1000)
    engine.submit_final_wager("center", 0)
    fin = engine.state.final
    assert fin is not None
    assert fin.wagers == {"left": 1000, "center": 0}


def test_lock_wagers_defaults_missing_to_zero_and_blocks_changes(engine: GameEngine) -> None:
    to_final(engine, 1000, 2000, 300)
    engine.submit_final_wager("left", 500)
    engine.lock_wagers()
    fin = engine.state.final
    assert fin is not None
    assert fin.wagers == {"left": 500, "center": 0, "right": 0}
    assert engine.state.phase == Phase.FINAL_LOCKED
    with pytest.raises(GameError):
        engine.submit_final_wager("left", 100)


def test_responses_only_during_final_clock(engine: GameEngine, sched: ManualScheduler) -> None:
    to_final(engine, 1000, 2000, 300)
    engine.lock_wagers()
    with pytest.raises(GameError):
        engine.submit_final_response("left", "too soon")
    engine.reveal_final_clue()
    s = engine.state
    assert s.phase == Phase.FINAL_ANSWERING
    assert s.timer is not None and s.timer.kind == TimerKind.FINAL and s.timer.duration == 60
    engine.submit_final_response("left", "  What is X?  ")
    engine.submit_final_response("left", "What is Y?")
    sched.advance(59.9)
    engine.submit_final_response("center", "Who is Z?")
    sched.advance(0.1)
    assert s.phase == Phase.FINAL_REVEAL
    with pytest.raises(GameError):
        engine.submit_final_response("right", "late")
    fin = s.final
    assert fin is not None
    assert fin.responses == {"left": "What is Y?", "center": "Who is Z?"}


def test_reveal_lowest_first_and_scoring(engine: GameEngine, sched: ManualScheduler) -> None:
    to_final(engine, 1000, 2000, 300)
    engine.submit_final_wager("left", 1000)
    engine.submit_final_wager("center", 1500)
    engine.submit_final_wager("right", 300)
    engine.lock_wagers()
    engine.reveal_final_clue()
    sched.advance(60)
    fin = engine.state.final
    assert fin is not None
    assert fin.order == ["right", "left", "center"]
    assert fin.current_team == "right"

    engine.show_final_response()
    assert fin.shown
    engine.judge(True)
    assert engine.state.scores["right"] == 300  # ruled, not scored yet
    assert fin.ruling is True and fin.current_team == "right"
    engine.reveal_final_wager()
    assert engine.state.scores["right"] == 600
    assert fin.current_team == "left" and not fin.shown and fin.ruling is None

    with pytest.raises(GameError):
        engine.show_standings()

    engine.judge(False)  # ruling without showing first shows the response too
    assert fin.shown and engine.state.scores["left"] == 1000
    engine.reveal_final_wager()
    assert engine.state.scores["left"] == 0
    engine.show_final_response()
    engine.judge(False)
    engine.reveal_final_wager()
    assert engine.state.scores["center"] == 500
    assert fin.results == {"right": True, "left": False, "center": False}

    with pytest.raises(GameError):
        engine.judge(True)
    with pytest.raises(GameError):
        engine.show_final_response()
    with pytest.raises(GameError):
        engine.reveal_final_wager()
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS


def test_reveal_order_tie_uses_podium_order(engine: GameEngine, sched: ManualScheduler) -> None:
    to_final(engine, 500, 500, 100)
    engine.lock_wagers()
    engine.reveal_final_clue()
    sched.advance(60)
    fin = engine.state.final
    assert fin is not None
    assert fin.order == ["right", "left", "center"]


def test_final_steps_in_order(engine: GameEngine) -> None:
    to_final(engine, 500, 0, 0)
    with pytest.raises(GameError):
        engine.reveal_final_clue()
    engine.lock_wagers()
    with pytest.raises(GameError):
        engine.lock_wagers()
