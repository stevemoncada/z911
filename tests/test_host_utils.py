"""Undo, manual adjust, reset, mid-game content edits, and the apply() command router."""

from __future__ import annotations

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import (
    HOST_COMMANDS,
    PLAYER_COMMANDS,
    BuzzResult,
    GameEngine,
    GameError,
    Phase,
    TimerKind,
)
from tests.helpers import SINGLE_DD, open_clue, play_correct


def test_adjust_score_any_time(engine: GameEngine) -> None:
    engine.adjust_score("center", 300)
    open_clue(engine)
    engine.adjust_score("center", -1000)
    assert engine.state.scores["center"] == -700
    assert engine.state.phase == Phase.OPEN


def test_undo_wrong_judgment_on_same_clue_restores_answering(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    open_clue(engine, 0, 1)
    engine.buzz("left", "l1")
    sched.advance(5)
    engine.judge(False)  # oops, meant Correct
    assert engine.state.phase == Phase.OPEN
    engine.undo()
    s = engine.state
    assert s.scores["left"] == 0
    assert s.phase == Phase.ANSWERING
    assert s.current is not None and s.current.buzzed_team == "left"
    assert s.current.locked_teams == []
    assert s.timer is not None  # clock restarted from full duration
    engine.judge(True)
    assert s.scores["left"] == 400


def test_undo_correct_judgment_on_revealed_clue(engine: GameEngine) -> None:
    engine.set_control("center")
    open_clue(engine)
    engine.buzz("right", "r1")
    engine.judge(True)
    assert engine.state.control == "right"
    engine.undo()
    assert engine.state.scores["right"] == 0
    assert engine.state.control == "center"
    # D8: undoing a Correct locks that team out and reopens the buzzers for the rest.
    assert engine.state.phase == Phase.OPEN
    assert engine.state.current is not None
    assert engine.state.current.locked_teams == ["right"]
    assert engine.state.current.buzzed_team is None


def test_undo_after_moving_on_reverses_score_and_control_only(engine: GameEngine) -> None:
    play_correct(engine, "right", 0, 0)
    assert engine.state.control == "right"
    engine.undo()
    s = engine.state
    assert s.scores["right"] == 0
    assert s.control == "left"
    assert s.phase == Phase.BOARD
    assert (0, 0) not in engine.remaining_cells("single")  # clue stays played


def test_undo_rebound_steps_back_one_judgment_at_a_time(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(False)
    engine.buzz("center", "c1")
    engine.judge(True)
    engine.undo()  # the Correct: center joins left in lockout; right may still buzz
    assert engine.state.scores == {"left": -200, "center": 0, "right": 0}
    assert engine.state.current is not None
    assert engine.state.current.buzzed_team is None
    assert engine.state.current.locked_teams == ["left", "center"]
    assert engine.state.phase == Phase.OPEN
    engine.undo()
    assert engine.state.scores == {"left": 0, "center": 0, "right": 0}
    assert engine.state.current is not None
    assert engine.state.current.buzzed_team == "left"
    with pytest.raises(GameError, match="nothing to undo"):
        engine.undo()


def test_undo_daily_double(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(800)
    engine.open_buzzers()
    engine.judge(False)
    engine.undo()
    assert engine.state.scores["left"] == 0
    engine.judge(True)
    assert engine.state.scores["left"] == 800


def test_undo_final_judgment(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.adjust_score("left", 1000)
    engine.end_round()
    engine.end_round()
    engine.submit_final_wager("left", 600)
    engine.lock_wagers()
    engine.reveal_final_clue()
    sched.advance(60)
    for _ in range(3):  # center ($0, wager $0) reveals first, then right ($0), then left
        engine.show_final_response()
        engine.judge(False)
        engine.reveal_final_wager()
    engine.show_standings()
    assert engine.state.scores["left"] == 400
    engine.undo()  # the wager reveal: back to "ruled wrong, wager hidden"
    fin = engine.state.final
    assert fin is not None
    assert engine.state.phase == Phase.FINAL_REVEAL
    assert fin.current_team == "left" and fin.ruling is False
    assert engine.state.scores["left"] == 1000
    engine.undo()  # the ruling: back to "response shown"
    fin = engine.state.final
    assert fin is not None
    assert fin.current_team == "left" and fin.ruling is None and fin.shown
    assert engine.state.scores["left"] == 1000
    engine.judge(True)
    engine.reveal_final_wager()
    assert engine.state.scores["left"] == 1600


def test_undo_keeps_seq_increasing(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(True)
    seq = engine.state.seq
    engine.undo()
    assert engine.state.seq == seq + 1


def test_reset_game(engine: GameEngine, sched: ManualScheduler) -> None:
    play_correct(engine, "center", 0, 0)
    open_clue(engine, 1, 1)
    engine.reset_game()
    s = engine.state
    assert s.round == "single" and s.phase == Phase.BOARD
    assert s.scores == {"left": 0, "center": 0, "right": 0}
    assert s.control is None and s.played == [] and s.undo == []
    assert s.timer is None
    assert sched.pending() == 0


def test_content_edit_mid_clue_does_not_disturb_state(
    engine: GameEngine, game: Game, sched: ManualScheduler
) -> None:
    open_clue(engine, 3, 3)
    engine.buzz("right", "r1")
    before = engine.snapshot()
    game.single.clue(3, 3).clue = "Fixed typo"
    game.single.categories[3].title = "New title"
    game.team_names["right"] = "The Rights"
    engine.set_content(game)
    after = engine.snapshot()
    assert after["seq"] == before["seq"] + 1  # broadcast gets a new seq
    assert {**after, "seq": 0} == {**before, "seq": 0}
    view = engine.projection("public")
    assert view["current"]["clue"] == "Fixed typo"
    assert view["current"]["category"] == "New title"
    assert view["teams"][2]["name"] == "The Rights"
    # Timers unaffected.
    sched.advance(3)
    assert engine.state.timer is not None and engine.state.timer.kind == TimerKind.ANSWER


def test_load_game_resets(engine: GameEngine) -> None:
    play_correct(engine, "left", 0, 0)
    engine.load_game(Game())
    assert engine.state.scores["left"] == 0
    assert engine.game.single.categories[0].title == ""


def test_apply_routes_commands(engine: GameEngine) -> None:
    engine.apply({"type": "pick_clue", "cat": 0, "row": 0})
    engine.apply({"type": "open_buzzers"})
    assert engine.apply({"type": "buzz", "team": "center", "device": "c1"}) == BuzzResult.WON
    engine.apply({"type": "judge", "correct": True})
    assert engine.state.scores["center"] == 200


def test_apply_rejects_bad_input(engine: GameEngine) -> None:
    with pytest.raises(GameError, match="unknown command"):
        engine.apply({"type": "hack"})
    with pytest.raises(GameError, match="bad"):
        engine.apply({"type": "pick_clue", "cat": 0})
    with pytest.raises(GameError, match="bad"):
        engine.apply({"type": "set_control", "team": "middle"})


def test_command_sets_cover_router() -> None:
    assert not HOST_COMMANDS & PLAYER_COMMANDS
    assert {"buzz", "final_wager", "final_response"} == PLAYER_COMMANDS


def test_failed_action_changes_nothing(engine: GameEngine) -> None:
    before = engine.snapshot()
    with pytest.raises(GameError):
        engine.judge(True)
    with pytest.raises(GameError):
        engine.back_to_board()
    assert engine.snapshot() == before
