"""Solo tables in the store: additive on v1 DBs, one active run per user+game, cascade, settings."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from mad_xix.solo import SoloRun, default_solo_settings
from mad_xix.store import GameStore, SoloRunConflict, StoreError
from tests.helpers import make_game

# The schema shipped before Z91-1053 (user_version 1, no solo tables).
V1_SCHEMA = """
CREATE TABLE games (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE active_game (
    id INTEGER PRIMARY KEY CHECK (id = 1), game_id INTEGER NOT NULL REFERENCES games(id)
);
CREATE TABLE live_state (
    game_id INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
    state TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
PRAGMA user_version = 1;
"""


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "game.db"


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")
        return {r[0] for r in rows}
    finally:
        conn.close()


def test_existing_v1_db_gains_solo_tables_with_data_intact(db: Path) -> None:
    conn = sqlite3.connect(db)
    conn.executescript(V1_SCHEMA)
    content = json.dumps(make_game().to_dict())
    conn.execute("INSERT INTO games (id, name, content) VALUES (1, 'MAD XIX', ?)", (content,))
    conn.execute("INSERT INTO active_game (id, game_id) VALUES (1, 1)")
    conn.execute("INSERT INTO live_state (game_id, state) VALUES (1, ?)", ('{"seq": 42}',))
    conn.commit()
    conn.close()
    assert "solo_runs" not in _tables(db)

    store = GameStore(db)
    assert store.active_game_id() == 1
    assert store.get_game(1).single.clue(0, 0).response == "SECRET-RESPONSE single 0/0"
    assert store.load_live_state(1) == {"seq": 42}
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 1  # no bump
    store.create_solo_run("user_a", 1, {"score": 0})
    store.close()
    assert {"solo_runs", "solo_settings", "solo_runs_active"} <= _tables(db)

    again = GameStore(db)  # reopening is idempotent
    assert len(again.list_solo_runs("user_a")) == 1
    assert again.load_live_state(1) == {"seq": 42}


def test_run_lifecycle_and_one_active_per_user_and_game(db: Path) -> None:
    store = GameStore(db)
    gid = store.create_game("G", make_game())
    other = store.create_game("H", make_game())
    run = SoloRun.new(store.get_game(gid))
    rid = store.create_solo_run("u", gid, run.snapshot())
    assert store.active_solo_run("u", gid) == rid
    assert store.active_solo_run("u", other) is None
    with pytest.raises(SoloRunConflict):
        store.create_solo_run("u", gid, run.snapshot())
    # Other user / other game are independent.
    store.create_solo_run("someone", gid, run.snapshot())
    store.create_solo_run("u", other, run.snapshot())

    rec = store.get_solo_run(rid, "u")
    assert rec.status == "active" and rec.state == run.snapshot() and rec.finished_at is None
    # Another user's id can't read, save or abandon it.
    with pytest.raises(StoreError, match="no solo run"):
        store.get_solo_run(rid, "someone")
    with pytest.raises(StoreError, match="no solo run"):
        store.save_solo_run(rid, "someone", {"score": 9}, finished=True)
    with pytest.raises(StoreError, match="no solo run"):
        store.abandon_solo_run(rid, "someone")
    assert store.get_solo_run(rid, "u").status == "active"
    assert store.get_solo_run(rid, "u").score == 0
    with pytest.raises(StoreError):
        store.get_solo_run(9999, "u")

    store.save_solo_run(rid, "u", {**run.snapshot(), "score": 1234}, finished=True)
    rec = store.get_solo_run(rid, "u")
    assert rec.status == "finished" and rec.score == 1234 and rec.finished_at is not None
    assert store.active_solo_run("u", gid) is None
    store.save_solo_run(rid, "u", run.snapshot(), finished=False)  # undo from results
    assert store.get_solo_run(rid, "u").status == "active"
    assert store.get_solo_run(rid, "u").finished_at is None
    store.save_solo_run(rid, "u", run.snapshot(), finished=True)

    new = store.create_solo_run("u", gid, run.snapshot())
    with pytest.raises(SoloRunConflict):  # can't reopen the old one while a new one is active
        store.save_solo_run(rid, "u", run.snapshot(), finished=False)
    replaced = store.create_solo_run("u", gid, run.snapshot(), replace=True)
    assert store.get_solo_run(new, "u").status == "abandoned"
    assert store.active_solo_run("u", gid) == replaced
    with pytest.raises(StoreError, match="abandoned"):
        store.save_solo_run(new, "u", run.snapshot(), finished=False)

    runs = store.list_solo_runs("u", gid)
    assert [r.id for r in runs] == [replaced, new, rid]
    assert [r.id for r in store.list_solo_runs("u", gid, "finished")] == [rid]
    assert len(store.list_solo_runs("u")) == 4

    store.abandon_solo_run(replaced, "u")
    assert store.active_solo_run("u", gid) is None
    with pytest.raises(StoreError, match="finished"):
        store.abandon_solo_run(rid, "u")
    with pytest.raises(StoreError):
        store.abandon_solo_run(9999, "u")
    with pytest.raises(StoreError):
        store.create_solo_run("u", 9999, run.snapshot())


def test_delete_game_cascades_its_solo_runs(db: Path) -> None:
    store = GameStore(db)
    keep = store.create_game("Keep", make_game())
    gone = store.create_game("Gone", make_game())
    store.set_active_game(keep)
    store.create_solo_run("u", gone, {"score": 0})
    kept = store.create_solo_run("u", keep, {"score": 0})
    store.delete_game(gone)
    assert [r.id for r in store.list_solo_runs("u")] == [kept]


def test_settings_round_trip_and_invalid_fallback(db: Path) -> None:
    store = GameStore(db)
    assert store.load_solo_settings("u") == default_solo_settings()
    s = {**default_solo_settings(), "reading_speed": 22, "early_lockout": 1.75}
    store.save_solo_settings("u", s)
    assert GameStore(db).load_solo_settings("u") == s
    assert store.load_solo_settings("other") == default_solo_settings()
    store._conn.execute(
        "UPDATE solo_settings SET settings = ? WHERE user_id = 'u'",
        (json.dumps({"reading_speed": 999, "answer": 12}),),
    )
    store._conn.commit()
    loaded = store.load_solo_settings("u")
    assert loaded["reading_speed"] == 15 and loaded["answer"] == 12
    store._conn.execute("UPDATE solo_settings SET settings = 'not json' WHERE user_id = 'u'")
    store._conn.commit()
    assert store.load_solo_settings("u") == default_solo_settings()
