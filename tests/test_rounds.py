"""Round transitions and starting control."""

from __future__ import annotations

import pytest

from mad_xix.engine import GameEngine, GameError, Phase
from tests.helpers import clear_round, open_clue, play_correct


def test_host_sets_starting_team_only_on_board(engine: GameEngine) -> None:
    engine.set_control("right")
    assert engine.state.control == "right"
    open_clue(engine)
    with pytest.raises(GameError):
        engine.set_control("left")


def test_control_follows_last_correct_answer(engine: GameEngine) -> None:
    play_correct(engine, "center", 0, 0)
    assert engine.state.control == "center"
    # A wrong answer or dead clue doesn't move control.
    open_clue(engine, 0, 1)
    engine.buzz("right", "r1")
    engine.judge(False)
    engine.kill_clue()
    engine.back_to_board()
    assert engine.state.control == "center"


def test_cleared_board_moves_to_double(engine: GameEngine) -> None:
    clear_round(engine)
    s = engine.state
    assert s.round == "double"
    assert s.phase == Phase.BOARD
    assert len(engine.remaining_cells("double")) == 30


def test_end_round_button(engine: GameEngine) -> None:
    play_correct(engine, "left", 0, 0)
    engine.end_round()
    assert engine.state.round == "double"
    assert engine.state.phase == Phase.BOARD


def test_end_round_from_revealed(engine: GameEngine) -> None:
    open_clue(engine)
    engine.kill_clue()
    engine.end_round()
    assert engine.state.round == "double"
    assert engine.state.current is None


def test_end_round_not_mid_clue(engine: GameEngine) -> None:
    open_clue(engine)
    with pytest.raises(GameError):
        engine.end_round()


def test_double_starts_with_lowest_score(engine: GameEngine) -> None:
    engine.adjust_score("left", 1000)
    engine.adjust_score("center", -200)
    engine.adjust_score("right", 400)
    engine.end_round()
    assert engine.state.control == "center"


def test_double_lowest_score_tie_goes_left_to_right(engine: GameEngine) -> None:
    engine.adjust_score("left", 1000)
    engine.end_round()
    assert engine.state.control == "center"  # center and right tie at 0


def test_double_values(engine: GameEngine) -> None:
    engine.end_round()
    engine.reveal_all_categories()
    engine.pick_clue(1, 0)
    engine.open_buzzers()
    engine.buzz("center", "c1")
    engine.judge(True)
    assert engine.state.scores["center"] == 400


def test_double_then_final(engine: GameEngine) -> None:
    engine.adjust_score("left", 500)
    engine.end_round()
    clear_round(engine)
    s = engine.state
    assert s.round == "final"
    assert s.phase == Phase.FINAL_WAGERS
    assert s.control is None


def test_board_actions_rejected_in_final(engine: GameEngine) -> None:
    engine.adjust_score("left", 500)
    engine.end_round()
    engine.end_round()
    with pytest.raises(GameError):
        engine.pick_clue(0, 0)
    with pytest.raises(GameError):
        engine.end_round()
