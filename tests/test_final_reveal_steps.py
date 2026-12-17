"""Final reveal in three steps per team: response -> Right/Wrong -> wager + score."""

from __future__ import annotations

import json
from typing import Any

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game, TeamId
from mad_xix.engine import HOST_COMMANDS, GameEngine, GameError, LiveState, Phase

WAGERS: dict[TeamId, int] = {"left": 700, "center": 1234, "right": 456}


def to_reveal(engine: GameEngine, sched: ManualScheduler) -> None:
    """Scores left 1000 / center 2000 / right 500; reveal order right, left, center."""
    engine.adjust_score("left", 1000)
    engine.adjust_score("center", 2000)
    engine.adjust_score("right", 500)
    engine.end_round()
    engine.end_round()
    for team, amount in WAGERS.items():
        engine.submit_final_wager(team, amount)
    engine.lock_wagers()
    engine.reveal_final_clue()
    engine.submit_final_response("right", "What is R?")
    engine.submit_final_response("left", "What is L?")
    sched.advance(60)
    assert engine.state.phase == Phase.FINAL_REVEAL


def pub_team(engine: GameEngine, team: str, viewer: Any = None) -> dict[str, Any]:
    ft: dict[str, Any] = engine.projection("public", viewer)["final"]["teams"][team]
    return ft


def scores(engine: GameEngine) -> dict[TeamId, int]:
    return dict(engine.state.scores)


def test_three_steps_for_every_team(engine: GameEngine, sched: ManualScheduler) -> None:
    to_reveal(engine, sched)
    rulings = {"right": True, "left": False, "center": True}
    expected = {"left": 1000, "center": 2000, "right": 500}
    for team in ("right", "left", "center"):
        fin = engine.state.final
        assert fin is not None and fin.current_team == team
        with pytest.raises(GameError, match="rule the response"):
            engine.reveal_final_wager()
        engine.show_final_response()
        assert pub_team(engine, team)["shown"] is True
        assert pub_team(engine, team)["correct"] is None

        engine.judge(rulings[team])
        assert scores(engine) == expected  # no score change at the ruling
        ft = pub_team(engine, team)
        assert ft["correct"] is rulings[team] and ft["wager"] is None and not ft["wager_shown"]
        assert fin.current_team == team
        with pytest.raises(GameError, match="already ruled"):
            engine.judge(not rulings[team])
        with pytest.raises(GameError):
            engine.show_standings()

        engine.reveal_final_wager()
        expected[team] += WAGERS[team] if rulings[team] else -WAGERS[team]
        assert scores(engine) == expected
        ft = pub_team(engine, team)
        assert ft["wager"] == WAGERS[team] and ft["wager_shown"] and ft["correct"] is rulings[team]
    fin = engine.state.final
    assert fin is not None and fin.current_team is None
    assert fin.results == rulings
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS
    assert scores(engine) == {"left": 300, "center": 3234, "right": 956}


def test_wager_never_public_before_step_3(engine: GameEngine, sched: ManualScheduler) -> None:
    to_reveal(engine, sched)
    engine.show_final_response()
    engine.judge(True)
    for viewer in (None, "left", "center"):
        text = json.dumps(engine.projection("public", viewer))
        assert '"wager": 456' not in text and "456" not in text
    assert pub_team(engine, "right", "right")["wager"] == 456  # own team still sees it
    assert engine.projection("host")["final"]["teams"]["right"]["wager"] == 456
    # Podium scores stay put for everyone, host included, until the wager is shown.
    for view in (engine.projection("host"), engine.projection("public")):
        assert {t["id"]: t["score"] for t in view["teams"]}["right"] == 500


def test_undo_each_step(engine: GameEngine, sched: ManualScheduler) -> None:
    to_reveal(engine, sched)
    engine.show_final_response()
    engine.judge(True)
    engine.reveal_final_wager()
    assert scores(engine)["right"] == 956

    engine.undo()  # step 3: wager hidden, score restored, still ruled right
    fin = engine.state.final
    assert fin is not None
    assert fin.current_team == "right" and fin.shown and fin.ruling is True
    assert "right" not in fin.results
    assert scores(engine)["right"] == 500
    assert pub_team(engine, "right")["wager"] is None
    assert pub_team(engine, "right")["correct"] is True

    engine.undo()  # step 2: ruling cleared, response still shown
    fin = engine.state.final
    assert fin is not None
    assert fin.current_team == "right" and fin.shown and fin.ruling is None
    assert pub_team(engine, "right")["correct"] is None
    assert scores(engine)["right"] == 500

    engine.judge(False)  # re-rule, then score
    engine.reveal_final_wager()
    assert scores(engine)["right"] == 44


def test_undo_reaches_back_into_previous_team(engine: GameEngine, sched: ManualScheduler) -> None:
    to_reveal(engine, sched)
    engine.show_final_response()
    engine.judge(True)
    engine.reveal_final_wager()
    engine.show_final_response()  # left's response: step 1 isn't undoable on its own
    engine.undo()  # so this undoes right's wager reveal
    fin = engine.state.final
    assert fin is not None
    assert fin.current_team == "right" and fin.ruling is True
    assert scores(engine)["right"] == 500


def test_show_standings_only_after_last_wager(engine: GameEngine, sched: ManualScheduler) -> None:
    to_reveal(engine, sched)
    for _ in range(2):
        engine.show_final_response()
        engine.judge(True)
        engine.reveal_final_wager()
    engine.show_final_response()
    with pytest.raises(GameError, match="every team"):
        engine.show_standings()
    engine.judge(True)
    with pytest.raises(GameError, match="every team"):
        engine.show_standings()  # ruled but wager not shown yet
    engine.reveal_final_wager()
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS


def test_adjustments_during_reveal(engine: GameEngine, sched: ManualScheduler) -> None:
    to_reveal(engine, sched)
    engine.show_final_response()
    engine.judge(True)
    engine.adjust_score("right", 100)  # between ruling and wager
    engine.reveal_final_wager()
    assert scores(engine)["right"] == 1056
    engine.adjust_score("left", -50)  # after the wager
    engine.undo()  # wager undone; both manual adjustments kept
    assert scores(engine)["right"] == 600 and scores(engine)["left"] == 950
    engine.undo()  # ruling undone; still kept
    assert scores(engine)["right"] == 600 and scores(engine)["left"] == 950
    fin = engine.state.final
    assert fin is not None and fin.ruling is None and fin.shown


def test_snapshot_round_trip_mid_reveal(
    engine: GameEngine, sched: ManualScheduler, game: Game
) -> None:
    to_reveal(engine, sched)
    engine.show_final_response()
    engine.judge(False)
    data = json.loads(json.dumps(engine.state.to_dict()))
    restored = GameEngine(game, sched, state=LiveState.from_dict(data))
    fin = restored.state.final
    assert fin is not None and fin.ruling is False
    restored.undo()  # the ruling record survives the snapshot
    fin = restored.state.final
    assert fin is not None and fin.ruling is None and fin.shown


def test_old_snapshot_mid_reveal_loads(
    engine: GameEngine, sched: ManualScheduler, game: Game
) -> None:
    """A snapshot from before the 3-step reveal: no ``ruling`` key, a team already judged and
    advanced (old one-step judge), the next team's response shown."""
    to_reveal(engine, sched)
    data = json.loads(json.dumps(engine.state.to_dict()))
    data["scores"]["right"] = 956
    fin = data["final"]
    fin.pop("ruling")
    fin["results"] = {"right": True}
    fin["reveal_index"] = 1
    fin["shown"] = True
    restored = GameEngine(game, sched, state=LiveState.from_dict(data))
    rf = restored.state.final
    assert rf is not None and rf.current_team == "left" and rf.ruling is None
    pub = restored.projection("public")["final"]["teams"]
    assert pub["right"]["wager"] == 456 and pub["right"]["correct"] is True
    assert pub["left"]["wager"] is None and pub["left"]["correct"] is None
    restored.judge(True)
    restored.reveal_final_wager()
    restored.show_final_response()
    restored.judge(True)
    restored.reveal_final_wager()
    restored.show_standings()
    assert restored.state.scores == {"left": 1700, "center": 3234, "right": 956}


def test_reveal_final_wager_is_a_host_command(engine: GameEngine) -> None:
    assert "reveal_final_wager" in HOST_COMMANDS
    with pytest.raises(GameError):
        engine.apply({"type": "reveal_final_wager"})  # not in Final yet
