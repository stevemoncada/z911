"""SQLite persistence (stdlib ``sqlite3``): game content, the active game, live-state snapshots.

Schema (``PRAGMA user_version = 1``)::

    games(id, name UNIQUE, content JSON, created_at, updated_at)
    active_game(id = 1, game_id -> games.id)          -- single row: which game is live
    live_state(game_id PK -> games.id, state JSON, updated_at)
    solo_runs(id, user_id, game_id -> games.id ON DELETE CASCADE, status, state JSON, score,
              created_at, updated_at, finished_at)   -- one 'active' run per (user_id, game_id)
    solo_settings(user_id PK, settings JSON, updated_at)

Migrations: every ``CREATE`` in ``_SCHEMA`` is ``IF NOT EXISTS`` and runs on every open, so
**purely additive tables / indexes don't bump ``user_version``** (the solo tables, Z91-1053,
were added that way). Reason: ``_migrate`` refuses a DB newer than the code, and a failed
deploy rolls back to the previous release; a bump would leave that old code unable to open the
DB. Old code simply ignores the extra tables. Bump only for changes old code can't live with.

Content is one JSON document per game (``Game.to_dict()``): the board is a fixed 6x5x2 shape that
is always read and written whole, and MCP edits are small read-modify-write transactions
(``update_game``). Live state is the engine's ``snapshot()``, rewritten on every transition by the
listener ``ActiveGame`` installs.

``open_active_engine`` is the server's boot path: it returns an ``ActiveGame`` (engine + current
game id; use ``switch()`` to change games so persistence follows). It loads the active game
(creating a blank "MAD XIX" game on an empty DB) and restores its snapshot — in-flight timers
restart from their full duration (see ``mad_xix.engine``).
"""

from __future__ import annotations

import json
import random
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .clock import Scheduler
from .content import Game
from .engine import GameEngine, LiveState, Seconds
from .solo import solo_settings_from

SCHEMA_VERSION = 1
DEFAULT_GAME_NAME = "MAD XIX"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS active_game (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    game_id INTEGER NOT NULL REFERENCES games(id)
);
CREATE TABLE IF NOT EXISTS live_state (
    game_id    INTEGER PRIMARY KEY REFERENCES games(id) ON DELETE CASCADE,
    state      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE IF NOT EXISTS solo_runs (
    id          INTEGER PRIMARY KEY,
    user_id     TEXT NOT NULL,
    game_id     INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    status      TEXT NOT NULL CHECK (status IN ('active', 'finished', 'abandoned')),
    state       TEXT NOT NULL,
    score       INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS solo_runs_active
    ON solo_runs(user_id, game_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS solo_runs_user ON solo_runs(user_id, game_id);
CREATE TABLE IF NOT EXISTS solo_settings (
    user_id    TEXT PRIMARY KEY,
    settings   TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
"""

_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
SoloStatus = Literal["active", "finished", "abandoned"]


class StoreError(LookupError):
    pass


class SoloRunConflict(StoreError):
    """An active run of that game already exists for this user (pass ``replace=True``)."""


@dataclass(frozen=True)
class SoloRunRecord:
    id: int
    user_id: str
    game_id: int
    status: SoloStatus
    state: dict[str, Any]
    score: int
    created_at: str
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True)
class SoloRunInfo:
    """A listing row (no state)."""

    id: int
    game_id: int
    status: SoloStatus
    score: int
    created_at: str
    updated_at: str
    finished_at: str | None


@dataclass(frozen=True)
class GameInfo:
    id: int
    name: str
    active: bool
    updated_at: str


class GameStore:
    """Thread-safe (one connection + lock) so the MCP layer may call it off the event loop."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA synchronous = NORMAL")
        self._migrate()

    def _migrate(self) -> None:
        with self._tx() as c:
            (version,) = c.execute("PRAGMA user_version").fetchone()
            if version > SCHEMA_VERSION:
                raise StoreError(f"database schema v{version} is newer than this code")
            # Idempotent: also adds tables introduced since (additive, no version bump).
            c.executescript(_SCHEMA)
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._conn:
            yield self._conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- games -----------------------------------------------------------------------------

    def create_game(self, name: str, game: Game | None = None) -> int:
        content = json.dumps((game or Game()).to_dict())
        with self._tx() as c:
            try:
                cur = c.execute("INSERT INTO games (name, content) VALUES (?, ?)", (name, content))
            except sqlite3.IntegrityError as e:
                raise StoreError(f"a game named {name!r} already exists") from e
            assert cur.lastrowid is not None
            return cur.lastrowid

    def list_games(self) -> list[GameInfo]:
        with self._tx() as c:
            active = self._active_id(c)
            rows = c.execute("SELECT id, name, updated_at FROM games ORDER BY id").fetchall()
        return [GameInfo(r["id"], r["name"], r["id"] == active, r["updated_at"]) for r in rows]

    def game_id_by_name(self, name: str) -> int:
        with self._tx() as c:
            row = c.execute("SELECT id FROM games WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise StoreError(f"no game named {name!r}")
        return int(row["id"])

    def get_game(self, game_id: int) -> Game:
        with self._tx() as c:
            return self._load(c, game_id)

    def save_game(self, game_id: int, game: Game) -> None:
        with self._tx() as c:
            self._save(c, game_id, game)

    def update_game(self, game_id: int, edit: Callable[[Game], None]) -> Game:
        """Atomic read-modify-write of one game's content. Returns the saved game."""
        with self._tx() as c:
            game = self._load(c, game_id)
            edit(game)
            self._save(c, game_id, game)
            return game

    def rename_game(self, game_id: int, name: str) -> None:
        with self._tx() as c:
            self._load(c, game_id)
            try:
                c.execute("UPDATE games SET name = ? WHERE id = ?", (name, game_id))
            except sqlite3.IntegrityError as e:
                raise StoreError(f"a game named {name!r} already exists") from e

    def delete_game(self, game_id: int) -> None:
        """Remove a game, its saved live state and its solo runs (FK cascade). Refuses the
        active game."""
        with self._tx() as c:
            self._load(c, game_id)
            if self._active_id(c) == game_id:
                raise StoreError("that game is the active one; switch to another game first")
            c.execute("DELETE FROM live_state WHERE game_id = ?", (game_id,))
            c.execute("DELETE FROM games WHERE id = ?", (game_id,))

    def copy_game(self, game_id: int, new_name: str) -> int:
        return self.create_game(new_name, self.get_game(game_id))

    def set_active_game(self, game_id: int) -> None:
        with self._tx() as c:
            self._load(c, game_id)
            c.execute(
                "INSERT INTO active_game (id, game_id) VALUES (1, ?) "
                "ON CONFLICT (id) DO UPDATE SET game_id = excluded.game_id",
                (game_id,),
            )

    def active_game_id(self) -> int | None:
        with self._tx() as c:
            return self._active_id(c)

    # ---- live state ------------------------------------------------------------------------

    def save_live_state(self, game_id: int, state: dict[str, Any]) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO live_state (game_id, state) VALUES (?, ?) "
                "ON CONFLICT (game_id) DO UPDATE SET state = excluded.state, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
                (game_id, json.dumps(state)),
            )

    def load_live_state(self, game_id: int) -> dict[str, Any] | None:
        with self._tx() as c:
            row = c.execute("SELECT state FROM live_state WHERE game_id = ?", (game_id,)).fetchone()
        return None if row is None else dict(json.loads(row["state"]))

    def clear_live_state(self, game_id: int) -> None:
        with self._tx() as c:
            c.execute("DELETE FROM live_state WHERE game_id = ?", (game_id,))

    # ---- solo runs (mad_xix.solo) ------------------------------------------------------------

    def create_solo_run(
        self, user_id: str, game_id: int, state: dict[str, Any], *, replace: bool = False
    ) -> int:
        """Start a run. If ``user_id`` already has an active run of this game: ``SoloRunConflict``,
        or with ``replace`` that run is marked abandoned first (same transaction)."""
        with self._tx() as c:
            self._load(c, game_id)
            row = c.execute(
                "SELECT id FROM solo_runs WHERE user_id = ? AND game_id = ? AND status = 'active'",
                (user_id, game_id),
            ).fetchone()
            if row is not None:
                if not replace:
                    raise SoloRunConflict("you already have an unfinished run of that game")
                c.execute(
                    f"UPDATE solo_runs SET status = 'abandoned', updated_at = {_NOW} WHERE id = ?",
                    (row["id"],),
                )
            cur = c.execute(
                "INSERT INTO solo_runs (user_id, game_id, status, state, score) "
                "VALUES (?, ?, 'active', ?, ?)",
                (user_id, game_id, json.dumps(state), _score_of(state)),
            )
            assert cur.lastrowid is not None
            return cur.lastrowid

    def get_solo_run(self, run_id: int, user_id: str) -> SoloRunRecord:
        """One of ``user_id``'s runs; someone else's run is reported as missing."""
        with self._tx() as c:
            row = c.execute(
                "SELECT * FROM solo_runs WHERE id = ? AND user_id = ?", (run_id, user_id)
            ).fetchone()
        if row is None:
            raise StoreError(f"no solo run with id {run_id}")
        return SoloRunRecord(
            id=int(row["id"]),
            user_id=str(row["user_id"]),
            game_id=int(row["game_id"]),
            status=row["status"],
            state=dict(json.loads(row["state"])),
            score=int(row["score"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            finished_at=row["finished_at"],
        )

    def save_solo_run(
        self, run_id: int, user_id: str, state: dict[str, Any], *, finished: bool
    ) -> None:
        """Persist one of ``user_id``'s runs; ``finished`` sets the status (an undo from the
        results screen passes False and the run is active again). Abandoned runs are read-only;
        someone else's run is reported as missing."""
        status = "finished" if finished else "active"
        with self._tx() as c:
            row = c.execute(
                "SELECT status FROM solo_runs WHERE id = ? AND user_id = ?", (run_id, user_id)
            ).fetchone()
            if row is None:
                raise StoreError(f"no solo run with id {run_id}")
            if row["status"] == "abandoned":
                raise StoreError("that run was abandoned")
            try:
                c.execute(
                    "UPDATE solo_runs SET state = ?, score = ?, status = ?, "
                    f"updated_at = {_NOW}, finished_at = CASE WHEN ? = 'finished' "
                    f"THEN COALESCE(finished_at, {_NOW}) ELSE NULL END "
                    "WHERE id = ? AND user_id = ?",
                    (json.dumps(state), _score_of(state), status, status, run_id, user_id),
                )
            except sqlite3.IntegrityError as e:  # reopening while a newer run is active
                raise SoloRunConflict("another run of that game is already active") from e

    def abandon_solo_run(self, run_id: int, user_id: str) -> None:
        """Mark one of ``user_id``'s unfinished runs abandoned (someone else's: not found)."""
        with self._tx() as c:
            cur = c.execute(
                f"UPDATE solo_runs SET status = 'abandoned', updated_at = {_NOW} "
                "WHERE id = ? AND user_id = ? AND status != 'finished'",
                (run_id, user_id),
            )
            if cur.rowcount == 0:
                row = c.execute(
                    "SELECT 1 FROM solo_runs WHERE id = ? AND user_id = ?", (run_id, user_id)
                ).fetchone()
                if row is None:
                    raise StoreError(f"no solo run with id {run_id}")
                raise StoreError("that run is already finished")

    def active_solo_run(self, user_id: str, game_id: int) -> int | None:
        with self._tx() as c:
            row = c.execute(
                "SELECT id FROM solo_runs WHERE user_id = ? AND game_id = ? AND status = 'active'",
                (user_id, game_id),
            ).fetchone()
        return None if row is None else int(row["id"])

    def list_solo_runs(
        self, user_id: str, game_id: int | None = None, status: SoloStatus | None = None
    ) -> list[SoloRunInfo]:
        """This user's runs, newest first; optionally one game and/or one status."""
        sql = (
            "SELECT id, game_id, status, score, created_at, updated_at, finished_at "
            "FROM solo_runs WHERE user_id = ?"
        )
        args: list[Any] = [user_id]
        if game_id is not None:
            sql += " AND game_id = ?"
            args.append(game_id)
        if status is not None:
            sql += " AND status = ?"
            args.append(status)
        with self._tx() as c:
            rows = c.execute(sql + " ORDER BY id DESC", args).fetchall()
        return [
            SoloRunInfo(
                id=int(r["id"]),
                game_id=int(r["game_id"]),
                status=r["status"],
                score=int(r["score"]),
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
                finished_at=r["finished_at"],
            )
            for r in rows
        ]

    def load_solo_settings(self, user_id: str) -> dict[str, Seconds]:
        """The user's solo settings; missing or invalid values fall back to the defaults."""
        with self._tx() as c:
            row = c.execute(
                "SELECT settings FROM solo_settings WHERE user_id = ?", (user_id,)
            ).fetchone()
        raw: object = None
        if row is not None:
            try:
                raw = json.loads(row["settings"])
            except ValueError:
                raw = None
        return solo_settings_from(raw)

    def save_solo_settings(self, user_id: str, settings: dict[str, Seconds]) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO solo_settings (user_id, settings) VALUES (?, ?) "
                "ON CONFLICT (user_id) DO UPDATE SET settings = excluded.settings, "
                f"updated_at = {_NOW}",
                (user_id, json.dumps(settings)),
            )

    # ---- helpers ---------------------------------------------------------------------------

    @staticmethod
    def _active_id(c: sqlite3.Connection) -> int | None:
        row = c.execute("SELECT game_id FROM active_game WHERE id = 1").fetchone()
        return None if row is None else int(row["game_id"])

    @staticmethod
    def _load(c: sqlite3.Connection, game_id: int) -> Game:
        row = c.execute("SELECT content FROM games WHERE id = ?", (game_id,)).fetchone()
        if row is None:
            raise StoreError(f"no game with id {game_id}")
        return Game.from_dict(json.loads(row["content"]))

    @staticmethod
    def _save(c: sqlite3.Connection, game_id: int, game: Game) -> None:
        cur = c.execute(
            "UPDATE games SET content = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE id = ?",
            (json.dumps(game.to_dict()), game_id),
        )
        if cur.rowcount == 0:
            raise StoreError(f"no game with id {game_id}")


def _score_of(state: dict[str, Any]) -> int:
    score = state.get("score", 0)
    return score if isinstance(score, int) and not isinstance(score, bool) else 0


class ActiveGame:
    """The live engine plus the id of the game it's playing; owns persistence and switching.

    The persistence listener reads ``self.game_id`` at save time, so after ``switch()`` snapshots
    land under the new game's id.
    """

    def __init__(self, store: GameStore, engine: GameEngine, game_id: int) -> None:
        self.store = store
        self.engine = engine
        self.game_id = game_id
        engine.subscribe(lambda e: store.save_live_state(self.game_id, e.snapshot()))

    def switch(self, game_id: int) -> None:
        """Make ``game_id`` the active game and resume its saved live state (or start fresh),
        carrying the outgoing game's timer settings over."""
        if game_id == self.game_id:
            return
        game = self.store.get_game(game_id)
        self.store.set_active_game(game_id)
        self.game_id = game_id  # rebind before the engine commits (and persists)
        # Timer settings carry into the incoming game (tuned on Rehearsal -> played on MAD XIX).
        settings = dict(self.engine.state.settings)
        self.engine.load_game(game, self.store.load_live_state(game_id), settings=settings)

    def reload_content(self) -> None:
        """Pick up content edits to the active game (live state untouched)."""
        self.engine.set_content(self.store.get_game(self.game_id))

    def edit_content(self, fn: Callable[[Game], None]) -> Game:
        """Read-modify-write the active game's content, then ``reload_content`` (broadcasts)."""
        saved = self.store.update_game(self.game_id, fn)
        self.reload_content()
        return saved


def activate_offline(store: GameStore, game_id: int) -> None:
    """Make ``game_id`` active without a running engine (``make activate-game``), carrying the
    outgoing game's timer settings into the incoming game's saved live state, like
    ``ActiveGame.switch``."""
    prev = store.active_game_id()
    store.set_active_game(game_id)
    if prev is None or prev == game_id:
        return
    old = store.load_live_state(prev)
    if old is None:
        return
    settings = LiveState.from_dict(old).settings
    snap = store.load_live_state(game_id)
    state = LiveState() if snap is None else LiveState.from_dict(snap)
    state.settings = settings
    store.save_live_state(game_id, state.to_dict())


def open_active_engine(
    store: GameStore, scheduler: Scheduler, *, rng: random.Random | None = None
) -> ActiveGame:
    """Boot path: load (or create) the active game, restore its live state, persist from now on.

    Restoring arms in-flight timers immediately, so with ``AsyncioScheduler`` call this inside
    the server's startup hook (event loop running) or give the scheduler an explicit loop.
    """
    game_id = store.active_game_id()
    if game_id is None:
        games = store.list_games()
        game_id = games[0].id if games else store.create_game(DEFAULT_GAME_NAME)
        store.set_active_game(game_id)
    game = store.get_game(game_id)
    snapshot = store.load_live_state(game_id)
    if snapshot is None:
        engine = GameEngine(game, scheduler, rng=rng)
        store.save_live_state(game_id, engine.snapshot())
    else:
        engine = GameEngine.restore(game, scheduler, snapshot, rng=rng)
    return ActiveGame(store, engine, game_id)
