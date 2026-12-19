"""Tiebreaker play (spec D10): tied teams only, first correct wins, "Still tied" fallback, never
changes scores."""

from __future__ import annotations

import json
import random

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game, TeamId, TiebreakerClue
from mad_xix.engine import (
    HOST_COMMANDS,
    BuzzResult,
    GameEngine,
    GameError,
    LiveState,
    Phase,
    TimerKind,
)
from mad_xix.hub import TEAMS_LOCKED_STARTED, Hub
from tests.test_final_shared_box import _hello, _joined, _refused, _say


def to_standings(engine: GameEngine, sched: ManualScheduler, scores: dict[TeamId, int]) -> None:
    """Play straight through to final_standings with these scores (all Final wagers $0)."""
    for team, amount in scores.items():
        engine.adjust_score(team, amount)
    engine.end_round()
    engine.end_round()
    engine.lock_wagers()
    engine.reveal_final_clue()
    sched.advance(60)
    for _ in range(3):
        engine.judge(False)
        engine.reveal_final_wager()
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS
    assert dict(engine.state.scores) == {"left": 0, "center": 0, "right": 0, **scores}


def to_open(engine: GameEngine) -> None:
    engine.play_tiebreaker()
    assert engine.state.phase == Phase.TIEBREAK_CATEGORY
    engine.show_tiebreaker_clue()
    assert engine.state.phase == Phase.TIEBREAK_READING
    engine.open_buzzers()
    assert engine.state.phase == Phase.TIEBREAK_OPEN


def answering(engine: GameEngine, sched: ManualScheduler, team: TeamId, name: str = "Ann") -> None:
    assert engine.buzz(team, f"{team}-phone", name) == BuzzResult.WON
    assert engine.state.phase == Phase.TIEBREAK_ANSWERING
    timer = engine.state.timer  # no lead-in: the answer clock starts with the buzz
    assert timer is not None and timer.kind == TimerKind.ANSWER
    assert timer.started_at == sched.now()


def tb_view(engine: GameEngine, team: TeamId | None = None) -> dict[str, object]:
    view = engine.projection("public", team)["tiebreak"]
    assert isinstance(view, dict)
    return view


def host_status(engine: GameEngine) -> dict[str, object]:
    status = engine.projection("host")["tiebreaker"]
    assert isinstance(status, dict)
    return status


# ---- gating ---------------------------------------------------------------------------------


def test_no_tie_no_tiebreaker(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 500, "center": 400})
    assert host_status(engine) == {
        "tied": [],
        "has_content": True,
        "played": False,
        "can_play": False,
    }
    with pytest.raises(GameError, match="no tie"):
        engine.play_tiebreaker()


def test_tie_without_content_is_disabled(game: Game, sched: ManualScheduler) -> None:
    game.tiebreaker = TiebreakerClue(category="Cat", clue="  ")
    engine = GameEngine(game, sched, rng=random.Random(7))
    to_standings(engine, sched, {"left": 500, "center": 500})
    status = host_status(engine)
    assert status["tied"] == ["left", "center"]
    assert status["has_content"] is False and status["can_play"] is False
    with pytest.raises(GameError, match="Clue Editor"):
        engine.play_tiebreaker()
    # Adding it mid-standings (MCP edit) enables it.
    game.tiebreaker = TiebreakerClue(clue="Q", response="A")
    engine.set_content(game)
    assert host_status(engine)["can_play"] is True
    engine.play_tiebreaker()
    assert tb_view(engine)["category"] == "Tiebreaker"  # blank category falls back


def test_tie_at_zero_or_below_counts(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": -200, "center": -200, "right": -400})
    assert host_status(engine)["tied"] == ["left", "center"]
    assert host_status(engine)["can_play"] is True
    before = dict(engine.state.scores)
    to_open(engine)
    assert dict(engine.state.scores) == before


def test_only_from_standings_and_only_once(engine: GameEngine, sched: ManualScheduler) -> None:
    with pytest.raises(GameError):
        engine.play_tiebreaker()  # Single board
    to_standings(engine, sched, {"left": 500, "center": 500})
    to_open(engine)
    answering(engine, sched, "left")
    engine.judge(True)
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS
    assert host_status(engine)["played"] is True and host_status(engine)["can_play"] is False
    with pytest.raises(GameError, match="already been played"):
        engine.play_tiebreaker()


def test_commands_are_host_commands() -> None:
    assert {"play_tiebreaker", "show_tiebreaker_clue"} <= HOST_COMMANDS


# ---- play -----------------------------------------------------------------------------------


def test_two_way_tie_right_wins(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 1000, "right": 1000, "center": 200})
    before = dict(engine.state.scores)
    engine.play_tiebreaker()
    assert engine.state.tiebreak is not None and engine.state.tiebreak.tied == ["left", "right"]
    engine.show_tiebreaker_clue()
    engine.open_buzzers()
    timer = engine.state.timer
    assert timer is not None and timer.kind == TimerKind.BUZZ_WINDOW
    answering(engine, sched, "right", "Zed")
    view = tb_view(engine)
    assert view["buzzed_team"] == "right" and view["buzzed_player"] == "Zed"
    engine.judge(True)
    assert engine.state.phase == Phase.TIEBREAK_DONE
    view = tb_view(engine)
    assert view["outcome"] == "won" and view["winner"] == "right"
    assert view["response"] == "SECRET-TB-RESPONSE"
    assert dict(engine.state.scores) == before  # never changes scores
    assert engine.state.timer is None
    rec = engine.state.undo[-1]
    assert rec.clue_key == "tiebreaker" and rec.delta == 0 and rec.correct


def test_three_way_tie_wrong_then_right(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 700, "center": 700, "right": 700})
    before = dict(engine.state.scores)
    to_open(engine)
    answering(engine, sched, "center")
    engine.judge(False)
    assert engine.state.phase == Phase.TIEBREAK_OPEN
    assert tb_view(engine)["locked_teams"] == ["center"]
    assert tb_view(engine)["buzzed_team"] is None
    assert engine.buzz("center", "center-phone2") == BuzzResult.TEAM_LOCKED
    answering(engine, sched, "left")
    engine.judge(False)
    assert engine.state.phase == Phase.TIEBREAK_OPEN
    answering(engine, sched, "right")
    engine.judge(True)
    assert tb_view(engine)["winner"] == "right"
    assert dict(engine.state.scores) == before
    assert [r.delta for r in engine.state.undo[-3:]] == [0, 0, 0]


def test_all_wrong_is_still_tied(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    before = dict(engine.state.scores)
    to_open(engine)
    answering(engine, sched, "left")
    engine.judge(False)
    answering(engine, sched, "center")
    engine.judge(False)
    assert engine.state.phase == Phase.TIEBREAK_DONE
    view = tb_view(engine)
    assert view["outcome"] == "still_tied" and view["winner"] is None
    assert view["response"] == "SECRET-TB-RESPONSE"
    assert dict(engine.state.scores) == before
    # Steve settles it by hand, then goes back to the standings.
    engine.adjust_score("center", 1)
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS
    assert engine.state.scores["center"] == 301


def test_buzz_window_timeout_is_still_tied(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    sched.advance(10)
    assert engine.state.phase == Phase.TIEBREAK_DONE
    assert tb_view(engine)["outcome"] == "still_tied"
    # ... also after a wrong reopened the buzzers.
    engine.reset_game()
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    answering(engine, sched, "left")
    engine.judge(False)
    sched.advance(10)
    assert tb_view(engine)["outcome"] == "still_tied"


def test_answer_clock_and_times_up(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.set_setting("answer", 7)
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    answering(engine, sched, "left")
    timer = engine.state.timer
    assert timer is not None and timer.duration == 7
    sched.advance(7)
    assert engine.state.times_up and engine.state.phase == Phase.TIEBREAK_ANSWERING
    engine.judge(True)  # times_up only signals; the host still judges


def test_non_tied_team_buzz_refused(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300, "right": 100})
    engine.play_tiebreaker()
    assert engine.buzz("right", "r") == BuzzResult.IGNORED  # category only: nothing to buzz
    engine.show_tiebreaker_clue()
    assert engine.buzz("right", "r") == BuzzResult.TEAM_LOCKED
    assert engine.buzz("left", "l") == BuzzResult.EARLY
    engine.open_buzzers()
    assert engine.buzz("right", "r") == BuzzResult.TEAM_LOCKED
    assert engine.buzz("left", "l") == BuzzResult.LOCKED_OUT  # early-buzz penalty still on
    assert engine.buzz("center", "c", "Cy") == BuzzResult.WON
    assert engine.buzz("left", "l2") == BuzzResult.TOO_LATE
    assert engine.buzz("center", "c", "Cy") == BuzzResult.ALREADY_IN
    assert engine.buzz("center", "c2") == BuzzResult.ALREADY_IN
    assert engine.buzz("right", "r") == BuzzResult.TEAM_LOCKED
    assert engine.state.phase == Phase.TIEBREAK_ANSWERING


def test_kill_and_cancel(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    engine.play_tiebreaker()
    engine.cancel_clue()  # mis-tap: back to standings, not played
    assert engine.state.phase == Phase.FINAL_STANDINGS and engine.state.tiebreak is None
    engine.play_tiebreaker()
    engine.show_tiebreaker_clue()
    engine.cancel_clue()
    assert engine.state.tiebreak is None
    to_open(engine)
    with pytest.raises(GameError):
        engine.cancel_clue()  # buzzers open: kill it instead
    with pytest.raises(GameError, match="no clue to void"):
        engine.throw_out()
    answering(engine, sched, "left")
    engine.kill_clue()
    assert engine.state.phase == Phase.TIEBREAK_DONE
    view = tb_view(engine)
    assert view["outcome"] == "still_tied" and view["buzzed_team"] is None
    assert engine.state.timer is None


# ---- undo -----------------------------------------------------------------------------------


def test_undo_correct_reopens_for_remaining(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300, "right": 300})
    before = dict(engine.state.scores)
    to_open(engine)
    answering(engine, sched, "left")
    engine.judge(True)
    assert engine.projection("host")["can_undo"] is True
    engine.undo()
    assert engine.state.phase == Phase.TIEBREAK_OPEN
    view = tb_view(engine)
    assert view["locked_teams"] == ["left"] and view["winner"] is None and view["outcome"] is None
    timer = engine.state.timer
    assert timer is not None and timer.kind == TimerKind.BUZZ_WINDOW
    assert dict(engine.state.scores) == before
    answering(engine, sched, "center")
    engine.judge(True)
    assert tb_view(engine)["winner"] == "center"


def test_undo_last_correct_with_none_left_is_still_tied(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    answering(engine, sched, "left")
    engine.judge(False)
    answering(engine, sched, "center")
    engine.judge(True)
    engine.undo()
    assert engine.state.phase == Phase.TIEBREAK_DONE
    assert tb_view(engine)["outcome"] == "still_tied"


def test_undo_wrong_returns_to_answering(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    answering(engine, sched, "left", "Lou")
    sched.advance(10)  # answer clock out
    assert engine.state.times_up
    engine.judge(False)
    answering(engine, sched, "center")  # another team's buzz after the wrong is discarded
    engine.undo()
    assert engine.state.phase == Phase.TIEBREAK_ANSWERING
    view = tb_view(engine)
    assert view["buzzed_team"] == "left" and view["buzzed_player"] == "Lou"
    assert view["locked_teams"] == []
    timer = engine.state.timer
    assert timer is not None and timer.kind == TimerKind.ANSWER and not engine.state.times_up


def test_undo_from_standings_goes_back_into_tiebreaker(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    answering(engine, sched, "left")
    engine.judge(True)
    engine.show_standings()
    engine.undo()
    assert engine.state.phase == Phase.TIEBREAK_OPEN
    assert tb_view(engine)["locked_teams"] == ["left"]


def test_undo_after_judgmentless_tiebreaker_rewinds_final_reveal(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    sched.advance(10)  # nobody buzzes: still tied, no tiebreaker judgments
    engine.show_standings()
    assert engine.state.phase == Phase.FINAL_STANDINGS
    engine.undo()  # the newest record is the last Final reveal step
    assert engine.state.phase == Phase.FINAL_REVEAL
    assert engine.state.tiebreak is None


def test_undo_during_tiebreaker_only_for_its_judgments(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    assert engine.projection("host")["can_undo"] is True  # the Final judgments
    engine.play_tiebreaker()
    assert engine.projection("host")["can_undo"] is False
    with pytest.raises(GameError, match="tiebreaker"):
        engine.undo()
    engine.cancel_clue()
    assert engine.projection("host")["can_undo"] is True


# ---- persistence + privacy -------------------------------------------------------------------


def test_snapshot_round_trip_and_restore(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    answering(engine, sched, "left", "Lou")
    engine.judge(False)
    snap = json.loads(json.dumps(engine.snapshot()))
    assert LiveState.from_dict(snap).to_dict() == engine.state.to_dict()
    sched2 = ManualScheduler()
    e2 = GameEngine.restore(engine.game, sched2, snap)
    assert e2.state.phase == Phase.TIEBREAK_OPEN
    timer = e2.state.timer
    assert timer is not None and timer.kind == TimerKind.BUZZ_WINDOW  # restarts in full
    sched2.advance(10)
    assert e2.state.tiebreak is not None and e2.state.tiebreak.outcome == "still_tied"
    # Undo survives the snapshot too.
    e3 = GameEngine.restore(engine.game, ManualScheduler(), snap)
    e3.undo()
    assert e3.state.phase == Phase.TIEBREAK_ANSWERING


def test_old_snapshot_without_tiebreak_loads() -> None:
    d = LiveState().to_dict()
    del d["tiebreak"]
    assert LiveState.from_dict(d).tiebreak is None


def _public_json(engine: GameEngine) -> list[str]:
    return [json.dumps(engine.projection("public", t)) for t in (None, "left", "center", "right")]


def test_projection_privacy(engine: GameEngine, sched: ManualScheduler) -> None:
    to_standings(engine, sched, {"left": 300, "center": 300})
    for js in _public_json(engine):
        assert "Tiebreaker" not in js and "SECRET-TB" not in js
    host = json.dumps(engine.projection("host"))
    assert "Tiebreaker clue text" not in host and "SECRET-TB" not in host  # not started yet

    engine.play_tiebreaker()
    for js in _public_json(engine):
        assert "Tiebreaker category" in js
        assert "Tiebreaker clue text" not in js and "SECRET-TB" not in js
    host = json.dumps(engine.projection("host"))
    assert "SECRET-TB-RESPONSE" in host and "SECRET-TB-NOTE" in host

    engine.show_tiebreaker_clue()
    engine.open_buzzers()
    answering(engine, sched, "left")
    engine.judge(False)
    for js in _public_json(engine):
        assert "Tiebreaker clue text" in js and "SECRET-TB" not in js

    answering(engine, sched, "center")
    engine.judge(False)  # still tied: response is public now, the note never
    for js in _public_json(engine):
        assert "SECRET-TB-RESPONSE" in js and "SECRET-TB-NOTE" not in js
    engine.show_standings()
    for js in _public_json(engine):
        assert "SECRET-TB-RESPONSE" in js and "SECRET-TB-NOTE" not in js


# ---- hub ------------------------------------------------------------------------------------


def test_hub_non_tied_phone_gets_team_locked_and_teams_lock(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    hub = Hub(lambda: engine)
    rita = hub.connect()
    lou = hub.connect()
    assert _joined(_say(hub, rita, _hello("right", "R1", "Rita")), "right")
    assert _joined(_say(hub, lou, _hello("left", "L1", "Lou")), "left")
    to_standings(engine, sched, {"left": 300, "center": 300})
    to_open(engine)
    replies = _say(hub, rita, {"type": "buzz", "id": 1})
    assert {"type": "buzz_result", "result": "team_locked", "locked_until": None, "id": 1} in [
        {k: m.get(k) for k in ("type", "result", "locked_until", "id")} for m in replies
    ]
    assert _refused(_say(hub, rita, _hello("left", "R1", "Rita")))  # no hopping onto a tied team
    replies = _say(hub, lou, {"type": "buzz", "id": 2})
    assert any(m["type"] == "buzz_result" and m["result"] == "won" for m in replies)
    tb = engine.projection("public", "right")["tiebreak"]
    assert tb["buzzed_team"] == "left" and tb["buzzed_player"] == "Lou"
    engine.judge(True)
    # Done: the tiebreaker lock is over, but the game has started, so still locked (Z91-1037).
    assert {"type": "error", "message": TEAMS_LOCKED_STARTED} in _say(
        hub, rita, _hello("left", "R1", "Rita")
    )


def test_tiebreak_early_buzz_uses_lockout_setting(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    engine.set_setting("early_lockout", 1.75)
    to_standings(engine, sched, {"left": 300, "center": 300})
    engine.play_tiebreaker()
    engine.show_tiebreaker_clue()
    t0 = sched.now()
    assert engine.buzz("left", "l") == BuzzResult.EARLY
    assert engine.device_locked_until("l") == pytest.approx(t0 + 1.75)
    engine.open_buzzers()
    sched.advance(1.7)
    assert engine.buzz("left", "l") == BuzzResult.LOCKED_OUT
    sched.advance(0.05)
    assert engine.buzz("left", "l", "Ann") == BuzzResult.WON
