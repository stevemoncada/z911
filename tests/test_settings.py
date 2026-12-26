"""Host-tunable timer settings: defaults, validation, undo/reset/switch survival, restore."""

from __future__ import annotations

import json

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import (
    HOST_COMMANDS,
    PLAYER_COMMANDS,
    BuzzResult,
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
    expected = {
        "buzz_window": 10,
        "answer": 10,
        "final": 60,
        "early_lockout": 1.0,
        "level_delay": 0,
        "level_lead": 3000,
    }
    assert default_settings() == expected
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


def test_answer_setting_starts_with_the_buzz(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.set_setting("answer", 5)
    open_clue(engine)
    engine.buzz("left", "l1")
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
    assert engine.state.settings == {**default_settings(), "buzz_window": 20, "final": 90}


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
    assert LiveState.from_dict(snap).settings == {**default_settings(), "final": 45}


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
    assert s.settings == {**default_settings(), "buzz_window": 8, "final": 75}  # ...carried over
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
    assert host["settings"] == {**default_settings(), "final": 100}
    assert host["setting_limits"]["final"] == {"default": 60, "min": 15, "max": 180, "step": 5}
    assert host["setting_limits"]["early_lockout"] == {
        "default": 1.0,
        "min": 0.25,
        "max": 3.0,
        "step": 0.25,
    }
    assert "settings" not in engine.projection("public")


# ---- early-buzz lockout (0.25 s steps) ---------------------------------------------------------


def test_early_lockout_steps_and_bounds(engine: GameEngine) -> None:
    for ok in (0.25, 0.5, 0.75, 1, 2.25, 3.0):
        engine.set_setting("early_lockout", ok)
        assert engine.state.settings["early_lockout"] == ok
        assert isinstance(engine.state.settings["early_lockout"], float)
    for bad in (0, 0.2, 0.3, 1.1, 3.25, -0.25, float("nan"), float("inf")):
        with pytest.raises(GameError):
            engine.set_setting("early_lockout", bad)
    assert engine.state.settings["early_lockout"] == 3.0


def test_early_lockout_apply_validation(engine: GameEngine) -> None:
    engine.apply({"type": "set_setting", "key": "early_lockout", "seconds": 1.75})
    assert engine.state.settings["early_lockout"] == 1.75
    engine.apply({"type": "set_setting", "key": "early_lockout", "seconds": 2})
    assert engine.state.settings["early_lockout"] == 2.0
    for bad in (True, "1", None, 0.1, 5):
        with pytest.raises(GameError):
            engine.apply({"type": "set_setting", "key": "early_lockout", "seconds": bad})
    assert engine.state.settings["early_lockout"] == 2.0


def test_timer_settings_stay_whole_seconds(engine: GameEngine) -> None:
    engine.apply({"type": "set_setting", "key": "answer", "seconds": 12.0})
    assert engine.state.settings["answer"] == 12
    assert isinstance(engine.state.settings["answer"], int)
    for bad in (12.5, 12.25):
        with pytest.raises(GameError, match="whole seconds"):
            engine.set_setting("answer", bad)


def test_default_lockout_is_one_second(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.pick_clue(0, 0)
    assert engine.buzz("left", "l1") == BuzzResult.EARLY
    assert engine.device_locked_until("l1") == pytest.approx(sched.now() + 1.0)


def test_changed_lockout_sets_duration(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.set_setting("early_lockout", 2.5)
    engine.pick_clue(0, 0)
    t0 = sched.now()
    assert engine.buzz("left", "l1") == BuzzResult.EARLY
    assert engine.device_locked_until("l1") == pytest.approx(t0 + 2.5)
    engine.open_buzzers()
    sched.advance(2.4)
    assert engine.buzz("left", "l1") == BuzzResult.LOCKED_OUT
    sched.advance(0.1)
    assert engine.buzz("left", "l1") == BuzzResult.WON


def test_short_lockout(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.set_setting("early_lockout", 0.25)
    engine.pick_clue(0, 0)
    engine.buzz("left", "l1")
    engine.open_buzzers()
    sched.advance(0.25)
    assert engine.buzz("left", "l1") == BuzzResult.WON


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 1.0), ("x", 1.0), (True, 1.0), (0.3, 1.0), (5, 1.0), (0, 1.0), (2, 2.0), (0.75, 0.75)],
)
def test_snapshot_early_lockout_values(game: Game, raw: object, expected: float) -> None:
    snap = json.loads(json.dumps(GameEngine(game, ManualScheduler()).snapshot()))
    snap["settings"]["early_lockout"] = raw
    assert LiveState.from_dict(snap).settings["early_lockout"] == expected
    del snap["settings"]["early_lockout"]
    assert LiveState.from_dict(snap).settings["early_lockout"] == 1.0


def test_early_lockout_lifecycle(game: Game, sched: ManualScheduler) -> None:
    store = GameStore(":memory:")
    rehearsal = store.create_game("Rehearsal", game)
    real = store.create_game("MAD XIX", game)
    store.set_active_game(rehearsal)
    active = open_active_engine(store, sched)
    e = active.engine
    e.set_setting("early_lockout", 1.5)
    e.reset_game()
    assert e.state.settings["early_lockout"] == 1.5
    restarted = open_active_engine(store, ManualScheduler()).engine
    assert restarted.state.settings["early_lockout"] == 1.5
    active.switch(real)
    assert active.engine.state.settings["early_lockout"] == 1.5
    active.engine.reset_settings()
    assert active.engine.state.settings["early_lockout"] == 1.0


def test_level_lead_must_be_a_500_step(engine: GameEngine) -> None:
    with pytest.raises(GameError, match=r"level lead must be \$500-\$10,000 in \$500 steps"):
        engine.set_setting("level_lead", 750)
    with pytest.raises(GameError):
        engine.set_setting("level_lead", 10500)
    engine.set_setting("level_lead", 500)
    assert engine.state.settings["level_lead"] == 500


def test_apply_value_and_seconds_keys(engine: GameEngine) -> None:
    engine.apply({"type": "set_setting", "key": "level_lead", "value": 4000})
    assert engine.state.settings["level_lead"] == 4000
    engine.apply({"type": "set_setting", "key": "level_delay", "seconds": 1.5})
    assert engine.state.settings["level_delay"] == 1.5
    engine.apply({"type": "set_setting", "key": "level_delay", "value": 0.5, "seconds": 2})
    assert engine.state.settings["level_delay"] == 0.5


def test_level_settings_survive_reset_game(engine: GameEngine) -> None:
    engine.set_setting("level_lead", 6000)
    engine.set_setting("level_delay", 1.25)
    engine.reset_game()
    assert engine.state.settings["level_lead"] == 6000
    assert engine.state.settings["level_delay"] == 1.25


def test_final_still_accepts_any_whole_second(engine: GameEngine) -> None:
    engine.set_setting("final", 47)
    assert engine.state.settings["final"] == 47
