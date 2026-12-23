"""SQLite persistence: content, active game, live snapshots, restore after restart."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import GameEngine, Phase, TimerKind
from mad_xix.store import DEFAULT_GAME_NAME, GameStore, StoreError, open_active_engine
from tests.helpers import SINGLE_DD, make_game, open_clue


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "game.db"


def test_games_crud_and_active(db: Path) -> None:
    store = GameStore(db)
    a = store.create_game("Main", make_game())
    b = store.copy_game(a, "Rehearsal")
    assert [g.name for g in store.list_games()] == ["Main", "Rehearsal"]
    assert store.active_game_id() is None
    store.set_active_game(b)
    assert [g.active for g in store.list_games()] == [False, True]
    assert store.get_game(b).single.clue(0, 0).response == "SECRET-RESPONSE single 0/0"
    assert store.game_id_by_name("Main") == a
    with pytest.raises(StoreError):
        store.create_game("Main")
    with pytest.raises(StoreError):
        store.set_active_game(999)
    with pytest.raises(StoreError):
        store.get_game(999)
    store.rename_game(b, "Dress rehearsal")
    assert store.game_id_by_name("Dress rehearsal") == b


def test_update_game_is_read_modify_write(db: Path) -> None:
    store = GameStore(db)
    gid = store.create_game("G")

    def edit(g: Game) -> None:
        g.single.categories[2].title = "Potent Potables"
        g.team_names["left"] = "Lefties"

    store.update_game(gid, edit)
    reopened = GameStore(db).get_game(gid)
    assert reopened.single.categories[2].title == "Potent Potables"
    assert reopened.team_name("left") == "Lefties"


def test_schema_version_set(db: Path) -> None:
    GameStore(db).close()
    store = GameStore(db)  # reopening an existing DB is a no-op
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 1


def test_open_active_engine_bootstraps_empty_db(db: Path, sched: ManualScheduler) -> None:
    store = GameStore(db)
    active = open_active_engine(store, sched)
    gid, engine = active.game_id, active.engine
    assert store.active_game_id() == gid
    assert store.list_games()[0].name == DEFAULT_GAME_NAME
    assert store.load_live_state(gid) == engine.snapshot()


def test_snapshot_written_on_every_transition(db: Path, sched: ManualScheduler) -> None:
    store = GameStore(db)
    gid = store.create_game("G", make_game())
    store.set_active_game(gid)
    engine = open_active_engine(store, sched).engine
    engine.set_control("left")
    assert store.load_live_state(gid) == engine.snapshot()
    open_clue(engine)
    assert store.load_live_state(gid) == engine.snapshot()
    sched.advance(10)  # timer-driven transition
    saved = store.load_live_state(gid)
    assert saved is not None and saved["phase"] == "revealed"


def test_restore_mid_game_after_restart(db: Path) -> None:
    store = GameStore(db)
    gid = store.create_game("G", make_game())
    store.set_active_game(gid)
    sched1 = ManualScheduler()
    e1 = open_active_engine(store, sched1, rng=random.Random(1)).engine
    e1.set_control("left")
    open_clue(e1, 0, 0)
    e1.buzz("center", "c1")
    e1.judge(True)
    e1.back_to_board()
    open_clue(e1, 1, 1)
    e1.buzz("right", "r1")
    e1.judge(False)  # rebound: buzz window open, right locked
    before = e1.snapshot()
    store.close()

    # "Process restart": new store, new scheduler at a later time.
    store2 = GameStore(db)
    sched2 = ManualScheduler(start=2_000_000.0)
    active2 = open_active_engine(store2, sched2)
    gid2, e2 = active2.game_id, active2.engine
    assert gid2 == gid
    s = e2.state
    assert s.scores == {"left": 0, "center": 200, "right": -400}
    assert s.control == "center"
    assert s.phase == Phase.OPEN
    assert s.current is not None and s.current.locked_teams == ["right"]
    assert s.undo and len(s.undo) == len(before["undo"])
    assert sorted(s.played) == sorted(before["played"])
    assert s.daily_doubles == {"single": ["single:5:4"]}
    # In-flight timer restarted from full duration on the new clock.
    assert s.timer is not None and s.timer.kind == TimerKind.BUZZ_WINDOW
    assert s.timer.started_at == 2_000_000.0
    sched2.advance(9.9)
    assert s.phase == Phase.OPEN
    sched2.advance(0.1)
    assert s.phase == Phase.REVEALED
    saved = store2.load_live_state(gid)
    assert saved is not None and saved["phase"] == "revealed"
    # Undo still works across the restart (moved past the rebound? no: same clue).
    e2.undo()
    assert e2.state.scores["right"] == 0


def test_restore_answering_restarts_answer_clock(sched: ManualScheduler, game: Game) -> None:
    e1 = GameEngine(game, sched)
    e1.set_control("left")
    open_clue(e1)
    e1.buzz("left", "l1")
    sched.advance(8)  # deep into the answer clock
    snap = json.loads(json.dumps(e1.snapshot()))
    sched2 = ManualScheduler()
    e2 = GameEngine.restore(game, sched2, snap)
    assert e2.state.timer is not None and e2.state.timer.kind == TimerKind.ANSWER
    sched2.advance(9.9)
    assert not e2.state.times_up
    sched2.advance(0.1)
    assert e2.state.times_up


def test_restore_old_lead_in_timer_as_fresh_answer_clock(
    sched: ManualScheduler, game: Game
) -> None:
    """Snapshots from before the lead-in was removed may hold a ``lead_in`` timer."""
    e1 = GameEngine(game, sched)
    e1.set_control("left")
    open_clue(e1)
    e1.buzz("left", "l1")
    snap = json.loads(json.dumps(e1.snapshot()))
    snap["timer"].update(kind="lead_in", duration=3.0)
    sched2 = ManualScheduler()
    e2 = GameEngine.restore(game, sched2, snap)
    timer = e2.state.timer
    assert timer is not None and timer.kind == TimerKind.ANSWER and timer.duration == 10
    assert e2.state.phase == Phase.ANSWERING
    sched2.advance(9.9)
    assert not e2.state.times_up
    sched2.advance(0.1)
    assert e2.state.times_up


def test_restore_final_clock(sched: ManualScheduler, game: Game) -> None:
    e1 = GameEngine(game, sched)
    e1.adjust_score("left", 500)
    e1.end_round()
    e1.end_round()
    e1.submit_final_wager("left", 100)
    e1.lock_wagers()
    e1.reveal_final_clue()
    e1.submit_final_response("left", "What is a restore?")
    sched.advance(55)
    sched2 = ManualScheduler()
    e2 = GameEngine.restore(game, sched2, e1.snapshot())
    sched2.advance(59)
    assert e2.state.phase == Phase.FINAL_ANSWERING
    sched2.advance(1)
    assert e2.state.phase == Phase.FINAL_REVEAL
    fin = e2.state.final
    assert fin is not None and fin.responses == {"left": "What is a restore?"}


def test_restore_daily_double_state(sched: ManualScheduler, game: Game) -> None:
    e1 = GameEngine(game, sched)
    e1.set_control("right")
    e1.reveal_all_categories()
    e1.pick_clue(*SINGLE_DD)
    e1.set_wager(900)
    e2 = GameEngine.restore(game, ManualScheduler(), e1.snapshot())
    assert e2.state.phase == Phase.READING
    assert e2.state.current is not None and e2.state.current.wager == 900
    e2.open_buzzers()
    e2.judge(True)
    assert e2.state.scores["right"] == 900


def test_restore_rejects_unknown_snapshot_version(sched: ManualScheduler, game: Game) -> None:
    snap = GameEngine(game, sched).snapshot()
    snap["version"] = 99
    with pytest.raises(ValueError):
        GameEngine.restore(game, sched, snap)


def test_content_edit_persists_without_touching_live_state(
    db: Path, sched: ManualScheduler
) -> None:
    store = GameStore(db)
    gid = store.create_game("G", make_game())
    store.set_active_game(gid)
    engine = open_active_engine(store, sched).engine
    engine.set_control("left")
    open_clue(engine)
    live = store.load_live_state(gid)

    def fix(g: Game) -> None:
        g.single.clue(0, 0).clue = "typo fixed"

    engine.set_content(store.update_game(gid, fix))
    saved = store.load_live_state(gid)
    assert live is not None and saved is not None
    assert {**saved, "seq": 0} == {**live, "seq": 0}
    assert engine.projection("public")["current"]["clue"] == "typo fixed"


def test_old_game_json_without_final_note_loads_and_restores(
    db: Path, sched: ManualScheduler
) -> None:
    """Z91-1051: games saved before the Final note existed load with a blank note, and a live
    snapshot saved with them still restores."""
    old = make_game().to_dict()
    assert old["final"]["note"] == "SECRET-FN-NOTE"
    del old["final"]["note"]
    assert Game.from_dict(old).final.note == ""
    store = GameStore(db)
    gid = store.create_game("Old", Game.from_dict(old))
    store.set_active_game(gid)
    engine = open_active_engine(store, sched).engine
    engine.set_control("left")
    open_clue(engine)
    store.close()

    store = GameStore(db)
    engine = open_active_engine(store, sched).engine
    assert engine.game.final.note == ""
    assert engine.projection("host")["current"] is not None
    assert engine.projection("host")["final"] is None
    store.close()
