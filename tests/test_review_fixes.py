"""Regression tests for review findings on the first engine cut."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from mad_xix.clock import AsyncioScheduler, ManualScheduler
from mad_xix.engine import GameEngine, GameError, Phase, TimerKind
from mad_xix.store import GameStore, open_active_engine
from tests.helpers import make_game, open_clue, play_correct

# 1. apply() rejects non-finite / non-integer / bool numbers as GameError.


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), 1.5, True, "200", None])
def test_apply_rejects_bad_numbers(engine: GameEngine, bad: object) -> None:
    before = engine.snapshot()
    for cmd in (
        {"type": "pick_clue", "cat": bad, "row": 0},
        {"type": "adjust_score", "team": "left", "delta": bad},
        {"type": "set_wager", "amount": bad},
        {"type": "final_wager", "team": "left", "amount": bad},
    ):
        with pytest.raises(GameError):
            engine.apply(cmd)
    assert engine.snapshot() == before


def test_apply_infinity_from_json(engine: GameEngine) -> None:
    msg = json.loads('{"type": "adjust_score", "team": "left", "delta": Infinity}')
    with pytest.raises(GameError):
        engine.apply(msg)


def test_apply_accepts_integral_float(engine: GameEngine) -> None:
    engine.apply({"type": "adjust_score", "team": "left", "delta": 200.0})
    assert engine.state.scores["left"] == 200


# 2. Switching games rebinds persistence to the new game id.


def test_switch_game_persists_under_new_id(tmp_path: Path, sched: ManualScheduler) -> None:
    store = GameStore(tmp_path / "g.db")
    a = store.create_game("A", make_game())
    b = store.create_game("B", make_game())
    store.set_active_game(a)
    active = open_active_engine(store, sched)
    active.engine.set_control("left")
    play_correct(active.engine, "left", 0, 0)
    a_state = store.load_live_state(a)

    active.switch(b)
    assert store.active_game_id() == b
    assert active.engine.state.scores["left"] == 0  # fresh state for B
    active.engine.set_control("right")
    assert store.load_live_state(a) == a_state  # A untouched
    saved_b = store.load_live_state(b)
    assert saved_b is not None and saved_b["control"] == "right"

    active.switch(a)  # resume A where it left off
    assert active.engine.state.scores["left"] == 200
    assert active.engine.state.seq > saved_b["seq"]


# 3. Final wager caps follow score changes before the clue is shown; every team stays in.


def to_final(e: GameEngine, left: int, center: int, right: int) -> None:
    for t, d in (("left", left), ("center", center), ("right", right)):
        e.adjust_score(t, d)  # type: ignore[arg-type]
    e.end_round()
    e.end_round()


def test_final_adjust_clamps_wagers_and_keeps_every_team(engine: GameEngine) -> None:
    to_final(engine, 1000, 500, 0)
    engine.submit_final_wager("left", 1000)
    engine.submit_final_wager("center", 500)
    engine.adjust_score("left", -400)  # wager clamped to new score
    engine.adjust_score("center", -700)  # drops below 0 -> stays in, wager clamped to $0
    engine.adjust_score("right", 300)  # climbs above 0 -> can now wager up to $300
    fin = engine.state.final
    assert fin is not None
    assert fin.eligible == ["left", "center", "right"]
    assert fin.wagers == {"left": 600, "center": 0}
    with pytest.raises(GameError):
        engine.submit_final_wager("center", 1)
    engine.submit_final_wager("right", 300)
    engine.lock_wagers()
    engine.adjust_score("left", -1000)  # still pre-clue: left's wager clamps to $0 after lock
    assert fin.eligible == ["left", "center", "right"]
    assert fin.wagers == {"left": 0, "center": 0, "right": 300}


def test_final_undo_score_only_reclamps_wager(engine: GameEngine) -> None:
    play_correct(engine, "center", 0, 0)  # center +200 (only positive score)
    engine.end_round()
    engine.end_round()
    fin = engine.state.final
    assert fin is not None and fin.eligible == ["left", "center", "right"]
    engine.submit_final_wager("center", 200)
    engine.undo()  # reverses center's +200 -> 0
    assert fin.eligible == ["left", "center", "right"] and fin.wagers == {"center": 0}


def test_final_adjust_after_clue_shown_keeps_wagers(engine: GameEngine) -> None:
    to_final(engine, 1000, 0, 0)
    engine.submit_final_wager("left", 800)
    engine.lock_wagers()
    engine.reveal_final_clue()
    engine.adjust_score("left", -900)
    fin = engine.state.final
    assert fin is not None and fin.eligible == ["left", "center", "right"]
    assert fin.wagers["left"] == 800  # no re-clamp once the clue is up


def test_old_snapshot_with_sat_out_team_plays_final(engine: GameEngine) -> None:
    to_final(engine, 1000, 0, -300)
    engine.submit_final_wager("left", 500)
    snap = engine.snapshot()
    snap["final"]["eligible"] = ["left"]  # what the old engine saved
    restored = GameEngine.restore(engine.game, engine.scheduler, snap)
    fin = restored.state.final
    assert fin is not None and fin.eligible == ["left", "center", "right"]
    restored.submit_final_wager("right", 0)
    restored.lock_wagers()
    assert fin.wagers == {"left": 500, "center": 0, "right": 0}


def test_old_snapshot_mid_final_answering_brings_teams_back(engine: GameEngine) -> None:
    to_final(engine, 1000, 0, -300)
    engine.submit_final_wager("left", 500)
    engine.lock_wagers()
    engine.reveal_final_clue()
    snap = engine.snapshot()
    snap["final"]["eligible"] = ["left"]
    snap["final"]["wagers"] = {"left": 500}
    restored = GameEngine.restore(engine.game, engine.scheduler, snap)
    fin = restored.state.final
    assert fin is not None and fin.eligible == ["left", "center", "right"]
    assert fin.wagers == {"left": 500, "center": 0, "right": 0}
    restored.submit_final_response("center", "a guess")  # no longer refused


def test_old_snapshot_mid_final_reveal_reveals_returned_teams_last(engine: GameEngine) -> None:
    to_final(engine, 1000, 0, -300)
    engine.submit_final_wager("left", 500)
    engine.lock_wagers()
    engine.reveal_final_clue()
    engine.scheduler.advance(1000)  # type: ignore[attr-defined]
    assert engine.state.phase == Phase.FINAL_REVEAL
    snap = engine.snapshot()
    snap["final"]["eligible"] = ["left"]
    snap["final"]["wagers"] = {"left": 500}
    snap["final"]["order"] = ["left"]
    restored = GameEngine.restore(engine.game, engine.scheduler, snap)
    fin = restored.state.final
    assert fin is not None and fin.order == ["left", "center", "right"]
    assert fin.wagers["center"] == 0


# 4. Exact-restore undo keeps later manual adjustments.


def test_undo_keeps_later_adjustments(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(True)
    engine.adjust_score("center", 1000)
    engine.adjust_score("left", 50)
    engine.undo()
    assert engine.state.phase == Phase.OPEN  # D8: undoing a Correct reopens the buzzers
    assert engine.state.scores == {"left": 50, "center": 1000, "right": 0}


def test_undo_twice_keeps_adjustments_across_both(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(False)
    engine.adjust_score("right", 100)
    engine.buzz("center", "c1")
    engine.judge(True)
    engine.adjust_score("right", 10)
    engine.undo()
    assert engine.state.scores == {"left": -200, "center": 0, "right": 110}
    engine.undo()
    assert engine.state.scores == {"left": 0, "center": 0, "right": 110}


def test_adjustments_survive_snapshot_roundtrip(engine: GameEngine) -> None:
    open_clue(engine)
    engine.buzz("left", "l1")
    engine.judge(True)
    engine.adjust_score("center", 300)
    e2 = GameEngine.restore(
        engine.game, ManualScheduler(), json.loads(json.dumps(engine.snapshot()))
    )
    e2.undo()
    assert e2.state.scores == {"left": 0, "center": 300, "right": 0}


# 5. set_content bumps seq.


def test_set_content_bumps_seq(engine: GameEngine) -> None:
    seq = engine.state.seq
    engine.set_content(engine.game)
    assert engine.state.seq == seq + 1


# 6. AsyncioScheduler and restore outside a running loop.


def test_restore_with_explicit_loop_outside_running_loop() -> None:
    sched0 = ManualScheduler()
    game = make_game()
    e1 = GameEngine(game, sched0)
    e1.set_control("left")
    open_clue(e1)
    loop = asyncio.new_event_loop()
    try:
        e2 = GameEngine.restore(game, AsyncioScheduler(loop), e1.snapshot())
        assert e2.state.timer is not None and e2.state.timer.kind == TimerKind.BUZZ_WINDOW
    finally:
        loop.close()


def test_scheduler_without_loop_gives_clear_error() -> None:
    sched = AsyncioScheduler()
    with pytest.raises(RuntimeError, match="startup hook"):
        sched.call_later(1, lambda: None)


def test_scheduler_binds_running_loop_in_startup_hook(tmp_path: Path) -> None:
    async def startup() -> bool:
        store = GameStore(tmp_path / "g.db")
        gid = store.create_game("G", make_game())
        store.set_active_game(gid)
        boot = open_active_engine(store, AsyncioScheduler())
        boot.engine.set_control("left")
        open_clue(boot.engine)
        # Simulate restart inside the running loop.
        restored = open_active_engine(GameStore(tmp_path / "g.db"), AsyncioScheduler())
        return restored.engine.state.timer is not None

    assert asyncio.run(startup())


# 7. Early-buzz lockouts don't grow without bound.


def test_device_lockouts_pruned(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.pick_clue(0, 0)
    for i in range(100):
        engine.buzz("left", f"dev{i}")
        sched.advance(1.1)  # past the 1 s default lockout
    assert len(engine._device_lockouts) == 1
