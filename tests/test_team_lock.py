"""Teams lock once the game's first clue is picked, until ``reset_game`` (Z91-1037)."""

from __future__ import annotations

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import GameEngine
from mad_xix.hub import TEAMS_LOCKED_STARTED, Hub
from tests.test_final_shared_box import _drain, _hello, _joined, _say


def _refused_started(replies: list[dict[str, object]]) -> bool:
    return {"type": "error", "message": TEAMS_LOCKED_STARTED} in replies


def test_engine_started_and_projection_flag(engine: GameEngine) -> None:
    assert not engine.started and not engine.teams_locked
    assert engine.projection("public")["teams_locked"] is False
    engine.pick_clue(0, 0)
    assert engine.started and engine.teams_locked
    for view in (engine.projection("public"), engine.projection("public", "left")):
        assert view["teams_locked"] is True
    assert engine.projection("host")["teams_locked"] is True
    engine.cancel_clue()  # the only pick taken back: not started any more
    assert not engine.started
    engine.pick_clue(0, 0)
    engine.kill_clue()
    engine.back_to_board()
    assert engine.started  # a played cell, no clue up
    engine.reset_game()
    assert not engine.started and not engine.teams_locked


def test_past_single_counts_as_started(engine: GameEngine) -> None:
    engine.end_round()
    assert engine.state.round == "double" and not engine.state.played
    assert engine.started


def test_restored_game_in_progress_is_locked(
    engine: GameEngine, game: Game, sched: ManualScheduler
) -> None:
    fresh = GameEngine.restore(game, sched, engine.snapshot())
    assert not fresh.teams_locked
    engine.pick_clue(1, 2)
    restored = GameEngine.restore(game, sched, engine.snapshot())
    assert restored.teams_locked


def test_hub_team_lock_after_first_pick(engine: GameEngine) -> None:
    hub = Hub(lambda: engine)
    phone = hub.connect()
    assert _joined(_say(hub, phone, _hello("left", "L1", "Ann")), "left")
    # Before the first pick a phone may switch freely.
    assert _joined(_say(hub, phone, _hello("right", "L1", "Ann")), "right")
    assert _joined(_say(hub, phone, _hello("left", "L1", "Ann")), "left")

    engine.pick_clue(0, 0)
    _drain(phone)
    # Known device, another team: refused, stays put.
    assert _refused_started(_say(hub, phone, _hello("center", "L1", "Ann")))
    assert phone.team == "left"
    # Same team, new name: fine.
    assert _joined(_say(hub, phone, _hello("left", "L1", "Annie")), "left")
    assert phone.name == "Annie"
    # After `leave`, and from a new connection, the device is still pinned to its team.
    _say(hub, phone, {"type": "leave"})
    assert _refused_started(_say(hub, phone, _hello("right", "L1", "Ann")))
    again = hub.connect()
    assert _refused_started(_say(hub, again, _hello("center", "L1", "Ann")))
    assert _joined(_say(hub, again, _hello("left", "L1", "Ann")), "left")
    # A late arrival (unseen device) may join any team.
    late = hub.connect()
    assert _joined(_say(hub, late, _hello("center", "LATE", "Dee")), "center")
    assert _refused_started(_say(hub, late, _hello("right", "LATE", "Dee")))

    # reset_game unlocks.
    engine.reset_game()
    assert _joined(_say(hub, again, _hello("right", "L1", "Ann")), "right")
    assert _joined(_say(hub, late, _hello("left", "LATE", "Dee")), "left")
