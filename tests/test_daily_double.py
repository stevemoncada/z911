"""Daily Double: placement, wager limits, no buzzing, ± wager judging."""

from __future__ import annotations

import random

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import MIN_DD_WAGER, BuzzResult, GameEngine, GameError, Phase, TimerKind
from tests.helpers import DOUBLE_DDS, SINGLE_DD, play_correct


def test_dd_pick_goes_to_wager(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    assert engine.state.phase == Phase.DD_WAGER
    assert engine.state.current is not None and engine.state.current.daily_double


def test_dd_minimum_wager_is_five(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    for bad in (0, 4):
        with pytest.raises(GameError, match=r"at least \$5"):
            engine.set_wager(bad)
    assert engine.state.phase == Phase.DD_WAGER
    engine.set_wager(MIN_DD_WAGER)
    assert engine.state.phase == Phase.READING
    assert engine.state.current is not None and engine.state.current.wager == 5
    with pytest.raises(GameError, match=r"at least \$5"):  # correcting it is checked too
        engine.set_wager(4)
    assert engine.state.current.wager == 5


def test_dd_max_wager_is_round_top_when_score_lower(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    assert engine.max_dd_wager() == 1000
    with pytest.raises(GameError, match=r"\$1,000"):
        engine.set_wager(1001)
    with pytest.raises(GameError):
        engine.set_wager(-1)
    engine.set_wager(1000)
    assert engine.state.phase == Phase.READING


def test_dd_max_wager_is_score_when_higher(engine: GameEngine) -> None:
    engine.adjust_score("left", 3400)
    engine.pick_clue(*SINGLE_DD)
    assert engine.max_dd_wager() == 3400
    engine.set_wager(3400)  # true Daily Double
    with pytest.raises(GameError):
        engine.set_wager(3401)


def test_dd_negative_score_can_still_wager_round_top(engine: GameEngine) -> None:
    engine.adjust_score("left", -800)
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(1000)
    assert engine.state.current is not None and engine.state.current.wager == 1000


def test_dd_double_round_top_is_2000(engine: GameEngine) -> None:
    engine.end_round()
    engine.reveal_all_categories()
    engine.pick_clue(*DOUBLE_DDS[0])
    assert engine.max_dd_wager() == 2000


def test_dd_no_buzzing_clock_runs_and_correct_adds_wager(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(700)
    assert engine.buzz("center", "c1") == BuzzResult.IGNORED  # never an early-buzz penalty
    engine.open_buzzers()  # "start clock" for a DD
    s = engine.state
    assert s.phase == Phase.ANSWERING
    assert s.timer is not None and s.timer.kind == TimerKind.ANSWER  # no lead-in
    assert engine.buzz("center", "c1") == BuzzResult.IGNORED
    sched.advance(15)
    assert s.times_up and s.phase == Phase.ANSWERING
    engine.judge(True)
    assert s.scores["left"] == 700
    assert s.control == "left"
    assert s.phase == Phase.REVEALED


def test_dd_wrong_subtracts_wager_and_ends_clue(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(500)
    engine.open_buzzers()
    engine.judge(False)
    s = engine.state
    assert s.scores["left"] == -500
    assert s.phase == Phase.REVEALED
    assert s.current is not None and s.current.outcome == "wrong"
    assert s.control == "left"


def test_dd_only_team_in_control_plays(engine: GameEngine) -> None:
    play_correct(engine, "right", 0, 0)
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(200)
    engine.open_buzzers()
    engine.judge(True)
    assert engine.state.scores == {"left": 0, "center": 0, "right": 400}


def test_dd_wager_required_before_clock(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    with pytest.raises(GameError):
        engine.open_buzzers()
    with pytest.raises(GameError):
        engine.judge(True)


def test_dd_wager_correctable_until_clock_starts(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(500)
    engine.set_wager(600)
    engine.open_buzzers()
    with pytest.raises(GameError):
        engine.set_wager(700)
    engine.judge(True)
    assert engine.state.scores["left"] == 600


def test_set_wager_outside_dd_fails(engine: GameEngine) -> None:
    engine.pick_clue(0, 0)
    with pytest.raises(GameError):
        engine.set_wager(100)


def test_random_placement_when_unset(sched: ManualScheduler) -> None:
    e = GameEngine(Game(), sched, rng=random.Random(1))
    e.set_control("left")
    e.reveal_all_categories()
    e.pick_clue(0, 0)
    assert len(e.state.daily_doubles["single"]) == 1
    e.kill_clue()
    e.end_round()
    e.reveal_all_categories()
    e.pick_clue(0, 0)
    dds = e.state.daily_doubles["double"]
    assert len(dds) == 2
    assert dds[0].split(":")[1] != dds[1].split(":")[1]  # different categories


def test_random_placement_fills_partial_authoring(game: Game, sched: ManualScheduler) -> None:
    game.double.clue(*DOUBLE_DDS[1]).daily_double = False
    e = GameEngine(game, sched, rng=random.Random(3))
    e.end_round()
    e.reveal_all_categories()
    e.pick_clue(5, 0)
    dds = e.state.daily_doubles["double"]
    assert len(dds) == 2
    assert "double:0:4" in dds
    assert dds[1].split(":")[1] != "0"


def test_dd_placement_fixed_once_round_starts(game: Game, sched: ManualScheduler) -> None:
    e = GameEngine(game, sched)
    e.set_control("left")
    e.reveal_all_categories()
    e.pick_clue(0, 0)
    e.kill_clue()
    e.back_to_board()
    # Moving the DD flag mid-round doesn't move the live Daily Double.
    game.single.clue(*SINGLE_DD).daily_double = False
    game.single.clue(1, 1).daily_double = True
    e.set_content(game)
    e.pick_clue(1, 1)
    assert e.state.phase == Phase.READING
    e.cancel_clue()
    e.pick_clue(*SINGLE_DD)
    assert e.state.phase == Phase.DD_WAGER


def test_dd_flags_edited_before_first_pick_apply(game: Game, sched: ManualScheduler) -> None:
    e = GameEngine(game, sched)
    e.set_control("left")
    game.single.clue(*SINGLE_DD).daily_double = False
    game.single.clue(1, 1).daily_double = True
    e.set_content(game)
    e.reveal_all_categories()
    e.pick_clue(1, 1)
    assert e.state.phase == Phase.DD_WAGER
