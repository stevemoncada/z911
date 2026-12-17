"""D8: undo reopens the buzzers after a mistaken Correct, and Throw out."""

from __future__ import annotations

import json

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import CurrentClue, GameEngine, GameError, Phase, TimerKind
from tests.helpers import SINGLE_DD, open_clue, play_correct


def cur(e: GameEngine) -> CurrentClue:
    c = e.state.current
    assert c is not None
    return c


# ---- undo on a regular clue that is still current ----------------------------------------------


def test_undo_correct_reopens_buzzers_for_the_rest(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    engine.set_setting("buzz_window", 7)
    open_clue(engine, 0, 1)  # $400, left in control
    engine.buzz("center", "c1", "Cat")
    sched.advance(3)
    engine.judge(True)
    assert engine.state.control == "center"
    engine.undo()
    s = engine.state
    assert s.scores == {"left": 0, "center": 0, "right": 0}  # no penalty from the undo
    assert s.control == "left"
    assert s.phase == Phase.OPEN
    assert cur(engine).locked_teams == ["center"]
    assert cur(engine).buzzed_team is None and cur(engine).buzzed_player is None
    assert cur(engine).outcome is None
    assert s.timer is not None and s.timer.kind == TimerKind.BUZZ_WINDOW
    assert s.timer.duration == 7  # fresh window from the settings
    assert s.settings["buzz_window"] == 7  # settings never reverted
    assert engine.buzz("center", "c1") == "team_locked"
    assert engine.buzz("right", "r1") == "won"
    engine.judge(True)
    assert engine.state.scores["right"] == 400


def test_undo_correct_window_expires_dead(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine)
    engine.buzz("center", "c1")
    engine.judge(True)
    engine.undo()
    sched.advance(engine.state.settings["buzz_window"])
    assert engine.state.phase == Phase.REVEALED
    assert cur(engine).outcome == "dead"
    assert engine.state.control == "left"


def test_undo_correct_when_others_already_locked_ends_dead(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(False)
    engine.buzz("center", "c1")
    engine.judge(False)
    engine.buzz("right", "r1")
    engine.judge(True)
    engine.undo()
    s = engine.state
    assert s.phase == Phase.REVEALED
    assert cur(engine).outcome == "dead"
    assert sorted(cur(engine).locked_teams) == ["center", "left", "right"]
    assert s.scores == {"left": -200, "center": -200, "right": 0}
    assert s.control == "left"
    assert s.timer is None


def test_undo_wrong_returns_to_that_team_with_a_fresh_clock(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    open_clue(engine)
    engine.buzz("left", "l1", "Ann")
    sched.advance(3 + engine.state.settings["answer"])  # lead-in + answer clock run out
    assert engine.state.times_up
    engine.judge(False)
    engine.buzz("center", "c1")  # another team buzzes after the Wrong
    engine.undo()  # ...nothing judged since, so this undoes the Wrong
    s = engine.state
    assert s.phase == Phase.ANSWERING
    assert cur(engine).buzzed_team == "left" and cur(engine).buzzed_player == "Ann"
    assert cur(engine).locked_teams == []
    assert s.scores["left"] == 0
    assert not s.times_up
    assert s.timer is not None and s.timer.kind == TimerKind.ANSWER
    assert s.timer.duration == s.settings["answer"]


def test_undo_correct_keeps_later_adjustments(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(True)
    engine.adjust_score("right", 75)
    engine.undo()
    assert engine.state.scores == {"left": 0, "center": 0, "right": 75}
    assert engine.state.phase == Phase.OPEN


def test_undo_daily_double_still_restores_exactly(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(500)
    engine.open_buzzers()
    engine.judge(True)
    engine.undo()
    s = engine.state
    assert s.phase == Phase.ANSWERING  # unchanged: re-judge the DD
    assert cur(engine).locked_teams == []
    assert s.scores["left"] == 0
    engine.judge(False)
    assert engine.state.scores["left"] == -500


def test_undo_after_moving_on_unchanged(engine: GameEngine) -> None:
    play_correct(engine, "center", 0, 0)
    engine.undo()
    s = engine.state
    assert s.phase == Phase.BOARD
    assert s.scores["center"] == 0
    assert s.control == "left"
    assert s.current is None


# ---- throw out -------------------------------------------------------------------------------


@pytest.mark.parametrize("phase", ["reading", "open", "answering", "dd_wager"])
def test_throw_out_in_each_live_phase(engine: GameEngine, phase: str) -> None:
    if phase == "dd_wager":
        engine.pick_clue(*SINGLE_DD)
    else:
        engine.pick_clue(1, 2)
        if phase != "reading":
            engine.open_buzzers()
        if phase == "answering":
            engine.buzz("right", "r1", "Rae")
    assert engine.state.phase == phase
    engine.throw_out()
    s = engine.state
    assert s.phase == Phase.REVEALED
    assert cur(engine).outcome == "thrown_out"
    assert cur(engine).buzzed_team is None and cur(engine).buzzed_player is None
    assert s.timer is None
    assert s.scores == {"left": 0, "center": 0, "right": 0}
    assert s.control == "left"
    key = cur(engine).key
    assert key in s.played
    engine.back_to_board()
    assert key in engine.state.played  # the cell stays used


def test_throw_out_after_wrongs_and_a_correct(engine: GameEngine) -> None:
    engine.adjust_score("left", 1000)  # before the clue: untouched
    open_clue(engine, 2, 0)
    engine.buzz("left", "l1")
    engine.judge(False)
    engine.adjust_score("center", 50)  # manual adjustment during the clue: kept
    engine.buzz("center", "c1")
    engine.judge(True)
    assert engine.state.control == "center"
    assert engine.state.phase == Phase.REVEALED
    engine.throw_out()
    s = engine.state
    assert s.scores == {"left": 1000, "center": 50, "right": 0}
    assert s.control == "left"  # back to who had it at the pick
    assert cur(engine).outcome == "thrown_out"
    assert [j.kind for j in s.undo] == ["throw_out"]
    assert len(s.undo[0].removed) == 2


def test_throw_out_during_rebound(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(False)
    assert engine.state.phase == Phase.OPEN
    engine.throw_out()
    assert engine.state.scores["left"] == 0
    assert engine.state.phase == Phase.REVEALED


def test_throw_out_daily_double_after_judgment(engine: GameEngine) -> None:
    engine.adjust_score("left", 300)
    engine.pick_clue(*SINGLE_DD)
    engine.set_wager(1000)
    engine.open_buzzers()
    engine.judge(False)
    assert engine.state.scores["left"] == -700
    engine.throw_out()
    assert engine.state.scores["left"] == 300
    assert cur(engine).outcome == "thrown_out"


def test_throw_out_restores_control_at_pick_not_earlier_judgments(engine: GameEngine) -> None:
    play_correct(engine, "right", 0, 0)  # right now picks
    open_clue(engine, 0, 1)
    engine.buzz("center", "c1")
    engine.judge(True)
    engine.throw_out()
    s = engine.state
    assert s.control == "right"
    assert s.scores == {"left": 0, "center": 0, "right": 200}
    # The earlier clue's judgment stays on the stack, under the throw-out record.
    assert [j.kind for j in s.undo] == ["judge", "throw_out"]


def test_throw_out_refused_when_not_on_a_clue(engine: GameEngine) -> None:
    with pytest.raises(GameError):
        engine.throw_out()
    open_clue(engine)
    engine.throw_out()
    with pytest.raises(GameError, match="already"):
        engine.throw_out()
    engine.back_to_board()
    with pytest.raises(GameError):
        engine.throw_out()


def test_throw_out_via_apply_is_a_host_command(engine: GameEngine) -> None:
    from mad_xix.engine import HOST_COMMANDS, PLAYER_COMMANDS

    assert "throw_out" in HOST_COMMANDS and "throw_out" not in PLAYER_COMMANDS
    open_clue(engine)
    engine.apply({"type": "throw_out"})
    assert cur(engine).outcome == "thrown_out"


def test_projection_hides_response_for_thrown_out(engine: GameEngine) -> None:
    open_clue(engine, 3, 3)
    engine.buzz("left", "l1")
    engine.judge(True)
    assert engine.projection("public")["current"]["response"]  # shown after a normal reveal
    engine.throw_out()
    for team in (None, "left", "center"):
        view = engine.projection("public", team)
        assert "SECRET" not in json.dumps(view)
        assert view["current"]["outcome"] == "thrown_out"
        assert "response" not in view["current"]
    host = engine.projection("host")
    assert host["current"]["response"] == "SECRET-RESPONSE single 3/3"


def test_undo_of_throw_out_restores_the_clue(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(False)
    engine.buzz("center", "c1", "Cy")
    engine.throw_out()
    engine.adjust_score("right", 25)  # after the throw-out: carried forward
    engine.undo()
    s = engine.state
    assert s.phase == Phase.ANSWERING
    assert cur(engine).buzzed_team == "center" and cur(engine).buzzed_player == "Cy"
    assert cur(engine).locked_teams == ["left"]
    assert cur(engine).outcome is None
    assert s.scores == {"left": -200, "center": 0, "right": 25}
    assert [j.kind for j in s.undo] == ["judge"]  # the Wrong is back on the stack
    assert s.timer is not None
    engine.judge(True)
    assert engine.state.scores["center"] == 200
    # ...and undoing further still works through the restored judgments.
    engine.undo()
    engine.undo()
    assert engine.state.scores == {"left": 0, "center": 0, "right": 25}
    assert engine.state.phase == Phase.ANSWERING
    assert cur(engine).buzzed_team == "left"


def test_undo_of_throw_out_after_moving_on(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("center", "c1")
    engine.judge(True)
    engine.throw_out()
    engine.back_to_board()
    assert engine.state.control == "left"
    engine.undo()  # moved on: the throw-out's score/control change is reversed
    s = engine.state
    assert s.phase == Phase.BOARD
    assert s.scores["center"] == 200
    assert s.control == "center"
    engine.undo()  # then the restored Correct, score/control only
    assert engine.state.scores["center"] == 0
    assert engine.state.control == "left"


def test_throw_out_survives_snapshot_roundtrip(
    engine: GameEngine, game: Game, sched: ManualScheduler
) -> None:
    open_clue(engine)
    engine.buzz("center", "c1")
    engine.judge(True)
    engine.throw_out()
    snap = json.loads(json.dumps(engine.snapshot()))
    e2 = GameEngine.restore(game, sched, snap)
    assert e2.state.current is not None and e2.state.current.outcome == "thrown_out"
    e2.undo()
    assert e2.state.scores["center"] == 200
    assert e2.state.phase == Phase.REVEALED
    assert e2.state.current is not None and e2.state.current.outcome == "correct"


def test_old_snapshot_without_control_at_pick(
    engine: GameEngine, game: Game, sched: ManualScheduler
) -> None:
    play_correct(engine, "right", 0, 0)
    open_clue(engine, 0, 1)
    engine.buzz("center", "c1")
    engine.judge(True)
    snap = json.loads(json.dumps(engine.snapshot()))
    del snap["current"]["control_at_pick"]
    for j in snap["undo"]:
        del j["correct"], j["kind"]
    e2 = GameEngine.restore(game, sched, snap)
    assert e2.state.current is not None and e2.state.current.control_at_pick is None
    e2.throw_out()  # falls back to the first judgment's prev_control
    assert e2.state.control == "right"
    assert e2.state.scores["center"] == 0
