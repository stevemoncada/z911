"""Host-tunable timer settings: defaults, validation, undo/reset/switch survival, restore."""

from __future__ import annotations

import json

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import (
    HOST_COMMANDS,
    PLAYER_COMMANDS,
    GameEngine,
    GameError,
    LiveState,
    Phase,
    TimerKind,
    default_settings,
)
from mad_xix.store import GameStore, activate_offline, open_active_engine
from tests.helpers import open_clue


def test_defaults() -> None:
    assert default_settings() == {"buzz_window": 10, "answer": 10, "final": 60}
    assert LiveState().settings == default_settings()


def test_set_setting_is_host_only() -> None:
    assert {"set_setting", "reset_settings"} <= HOST_COMMANDS
    assert not {"set_setting", "reset_settings"} & PLAYER_COMMANDS


@pytest.mark.parametrize(
    ("key", "lo", "hi"), [("buzz_window", 3, 30), ("answer", 5, 60), ("final", 15, 180)]
)
def test_ranges(engine: GameEngine, key: str, lo: int, hi: int) -> None:
    engine.set_setting(key, lo)
    engine.set_setting(key, hi)
    assert engine.state.settings[key] == hi
    for bad in (lo - 1, hi + 1):
        with pytest.raises(GameError):
            engine.set_setting(key, bad)
    assert engine.state.settings[key] == hi


def test_apply_validation(engine: GameEngine) -> None:
    engine.apply({"type": "set_setting", "key": "answer", "seconds": 20})
    assert engine.state.settings["answer"] == 20
    for bad in (
        {"type": "set_setting", "key": "lead_in", "seconds": 5},
        {"type": "set_setting", "key": "nope", "seconds": 5},
        {"type": "set_setting", "key": "answer", "seconds": 7.5},
        {"type": "set_setting", "key": "answer", "seconds": "7"},
        {"type": "set_setting", "key": "answer", "seconds": True},
        {"type": "set_setting", "key": "answer"},
    ):
        with pytest.raises(GameError):
            engine.apply(bad)
    assert engine.state.settings["answer"] == 20
    engine.apply({"type": "reset_settings"})
    assert engine.state.settings == default_settings()


def test_change_applies_to_next_timer_only(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine)
    engine.set_setting("buzz_window", 4)  # running 10 s window keeps its duration
    sched.advance(9.9)
    assert engine.state.phase == Phase.OPEN
    sched.advance(0.1)
    assert engine.state.phase == Phase.REVEALED
    engine.back_to_board()
    open_clue(engine, 1, 0)
    assert engine.state.timer is not None and engine.state.timer.duration == 4
    sched.advance(4)
    assert engine.state.phase == Phase.REVEALED


def test_answer_setting_after_constant_lead_in(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.set_setting("answer", 5)
    open_clue(engine)
    engine.buzz("left", "l1")
    assert engine.state.timer is not None and engine.state.timer.duration == 3
    sched.advance(3)
    assert engine.state.timer is not None
    assert engine.state.timer.kind == TimerKind.ANSWER and engine.state.timer.duration == 5
    sched.advance(5)
    assert engine.state.times_up


def test_undo_never_reverts_settings(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(False)
    engine.set_setting("buzz_window", 20)
    engine.set_setting("final", 90)
    engine.undo()  # restores the pre-judgment snapshot on the same clue
    assert engine.state.phase == Phase.ANSWERING
    assert engine.state.settings == {"buzz_window": 20, "answer": 10, "final": 90}


def test_reset_game_keeps_settings(engine: GameEngine) -> None:
    engine.set_setting("answer", 30)
    engine.adjust_score("left", 500)
    engine.reset_game()
    assert engine.state.scores["left"] == 0
    assert engine.state.settings["answer"] == 30


def test_snapshot_roundtrip_and_missing_values(game: Game, sched: ManualScheduler) -> None:
    e1 = GameEngine(game, sched)
    e1.set_setting("final", 120)
    snap = json.loads(json.dumps(e1.snapshot()))
    assert snap["settings"]["final"] == 120
    assert LiveState.from_dict(snap).settings["final"] == 120
    # Old snapshots (no settings) and junk values fall back to defaults.
    del snap["settings"]
    assert LiveState.from_dict(snap).settings == default_settings()
    snap["settings"] = {"buzz_window": 999, "answer": "x", "final": 45}
    assert LiveState.from_dict(snap).settings == {"buzz_window": 10, "answer": 10, "final": 45}


def test_restore_rearms_with_current_setting(game: Game, sched: ManualScheduler) -> None:
    e1 = GameEngine(game, sched)
    e1.set_control("left")
    e1.set_setting("buzz_window", 7)
    open_clue(e1)
    sched.advance(5)
    sched2 = ManualScheduler()
    e2 = GameEngine.restore(game, sched2, e1.snapshot())
    assert e2.state.settings["buzz_window"] == 7
    sched2.advance(6.9)
    assert e2.state.phase == Phase.OPEN
    sched2.advance(0.1)
    assert e2.state.phase == Phase.REVEALED


def test_settings_persist_across_restart(game: Game, sched: ManualScheduler) -> None:
    store = GameStore(":memory:")
    store.create_game("MAD XIX", game)
    active = open_active_engine(store, sched)
    active.engine.set_setting("answer", 25)
    active2 = open_active_engine(store, ManualScheduler())
    assert active2.engine.state.settings["answer"] == 25


def test_switch_copies_settings_into_incoming_game(game: Game, sched: ManualScheduler) -> None:
    store = GameStore(":memory:")
    rehearsal = store.create_game("Rehearsal", game)
    real = store.create_game("MAD XIX", game)
    store.set_active_game(real)
    active = open_active_engine(store, sched)
    active.engine.adjust_score("left", 800)  # MAD XIX has its own saved live state
    active.switch(rehearsal)  # Rehearsal: fresh state
    assert active.engine.state.settings == default_settings()
    active.engine.set_setting("buzz_window", 8)
    active.engine.set_setting("final", 75)
    active.switch(real)
    s = active.engine.state
    assert s.scores["left"] == 800  # its own live state resumed...
    assert s.settings == {"buzz_window": 8, "answer": 10, "final": 75}  # ...with carried settings
    saved = store.load_live_state(real)
    assert saved is not None and saved["settings"]["buzz_window"] == 8


def test_offline_activate_copies_settings(game: Game, sched: ManualScheduler) -> None:
    store = GameStore(":memory:")
    rehearsal = store.create_game("Rehearsal", game)
    real = store.create_game("MAD XIX", game)
    unplayed = store.create_game("Spare", game)
    store.set_active_game(rehearsal)
    active = open_active_engine(store, sched)
    active.engine.set_setting("answer", 12)
    active.engine.adjust_score("center", 300)
    store.save_live_state(real, {**LiveState().to_dict(), "scores": {"right": 400}})
    activate_offline(store, real)
    assert store.active_game_id() == real
    saved = store.load_live_state(real)
    assert saved is not None
    assert saved["settings"]["answer"] == 12 and saved["scores"]["right"] == 400
    activate_offline(store, unplayed)  # no saved state yet: a fresh one carries the settings
    fresh = store.load_live_state(unplayed)
    assert fresh is not None and fresh["settings"]["answer"] == 12
    assert open_active_engine(store, ManualScheduler()).engine.state.settings["answer"] == 12


def test_host_projection_has_settings(engine: GameEngine) -> None:
    engine.set_setting("final", 100)
    host = engine.projection("host")
    assert host["settings"] == {"buzz_window": 10, "answer": 10, "final": 100}
    assert host["setting_limits"]["final"] == {"default": 60, "min": 15, "max": 180, "step": 5}
    assert "settings" not in engine.projection("public")
