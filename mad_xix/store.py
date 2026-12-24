"""SQLite persistence (stdlib ``sqlite3``): game content, the active game, live-state snapshots.

Schema (``PRAGMA user_version = 1``)::

    games(id, name UNIQUE, content JSON, created_at, updated_at)
    active_game(id = 1, game_id -> games.id)          -- single row: which game is live
    live_state(game_id PK -> games.id, state JSON, updated_at)
    solo_runs(id, user_id, game_id -> games.id ON DELETE CASCADE, status, state JSON, score,
              created_at, updated_at, finished_at)   -- one 'active' run per (user_id, game_id)
    solo_settings(user_id PK, settings JSON, updated_at)
    rating_dimensions(key PK, label, low_label, high_label, position, relative_to_value,
                      hidden_at)                      -- global; seeded once (empty table only)
    clue_ratings(id, user_id, run_id -> solo_runs.id ON DELETE SET NULL,
                 game_id -> games.id ON DELETE SET NULL, round, cat, row, snapshot JSON,
                 outcome, buzz_ms, scores JSON, note, created_at, updated_at)
                                                      -- UNIQUE (run_id, round, cat, row)
    taste_profile(id = version, body, refreshed_through, created_at)   -- append-only

Migrations: every ``CREATE`` in ``_SCHEMA`` is ``IF NOT EXISTS`` and runs on every open, so
**purely additive tables / indexes don't bump ``user_version``** (the solo tables, Z91-1053,
and the clue-rating tables, Z91-1060, were added that way). Reason: ``_migrate`` refuses a
DB newer than the code, and a failed deploy rolls back to the previous release; a bump would
leave that old code unable to open the DB. Old code simply ignores the extra tables. Bump only
for changes old code can't live with.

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
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .clock import Scheduler
from .content import NUM_CATEGORIES, NUM_ROWS, Game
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
CREATE TABLE IF NOT EXISTS rating_dimensions (
    key               TEXT PRIMARY KEY,
    label             TEXT NOT NULL,
    low_label         TEXT NOT NULL,
    high_label        TEXT NOT NULL,
    position          INTEGER NOT NULL,
    relative_to_value INTEGER NOT NULL DEFAULT 0,
    hidden_at         REAL
);
CREATE TABLE IF NOT EXISTS clue_ratings (
    id         INTEGER PRIMARY KEY,
    user_id    TEXT NOT NULL,
    run_id     INTEGER REFERENCES solo_runs(id) ON DELETE SET NULL,
    game_id    INTEGER REFERENCES games(id) ON DELETE SET NULL,
    round      TEXT NOT NULL CHECK (round IN ('single', 'double', 'final')),
    cat        INTEGER NOT NULL,
    row        INTEGER NOT NULL,
    snapshot   TEXT NOT NULL,
    outcome    TEXT CHECK (outcome IN ('right', 'wrong', 'unanswered')),
    buzz_ms    INTEGER,
    scores     TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (run_id, round, cat, row)
);
CREATE INDEX IF NOT EXISTS clue_ratings_updated ON clue_ratings(updated_at, id);
CREATE INDEX IF NOT EXISTS clue_ratings_game ON clue_ratings(game_id);
CREATE TABLE IF NOT EXISTS taste_profile (
    id                INTEGER PRIMARY KEY,
    body              TEXT NOT NULL,
    refreshed_through REAL,
    created_at        REAL NOT NULL
);
"""

# key, label, low_label, high_label, relative_to_value (spec "Data"); seeded on an empty table.
DEFAULT_RATING_DIMENSIONS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("difficulty", "Difficulty", "too easy", "too hard", True),
    ("obscurity", "Obscurity", "common", "obscure", False),
    ("category_fit", "Category fit", "loose", "spot on", False),
    ("fairness", "Fairness", "unfair", "fair", False),
    ("fun", "Fun", "meh", "loved it", False),
)
SCORE_MIN, SCORE_MAX = -3, 3  # 7-stop slider; 0 = not set (never stored)
MAX_RATING_NOTE = 500
MAX_PROFILE_BYTES = 40 * 1024
MAX_DIMENSION_LABEL = 40
RatingRound = Literal["single", "double", "final"]
RatingOutcome = Literal["right", "wrong", "unanswered"]
_DIMENSION_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")

_NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"
SoloStatus = Literal["active", "finished", "abandoned"]


class StoreError(LookupError):
    pass


class SoloRunConflict(StoreError):
    """An active run of that game already exists for this user (pass ``replace=True``)."""


class RatingError(ValueError):
    """Bad rating / dimension / profile input (message is user-safe)."""


@dataclass(frozen=True)
class RatingDimension:
    key: str
    label: str
    low_label: str
    high_label: str
    position: int
    relative_to_value: bool
    hidden_at: float | None

    @property
    def hidden(self) -> bool:
        return self.hidden_at is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "low_label": self.low_label,
            "high_label": self.high_label,
            "position": self.position,
            "relative_to_value": self.relative_to_value,
            "hidden_at": self.hidden_at,
        }


@dataclass(frozen=True)
class ClueRating:
    id: int
    user_id: str
    run_id: int | None
    game_id: int | None
    round: RatingRound
    cat: int
    row: int
    snapshot: dict[str, Any]
    outcome: RatingOutcome | None
    buzz_ms: int | None
    scores: dict[str, int]
    note: str
    created_at: float
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "run_id": self.run_id,
            "game_id": self.game_id,
            "round": self.round,
            "cat": self.cat,
            "row": self.row,
            "snapshot": self.snapshot,
            "outcome": self.outcome,
            "buzz_ms": self.buzz_ms,
            "scores": self.scores,
            "note": self.note,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class TasteProfile:
    version: int
    body: str
    refreshed_through: float | None
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "body": self.body,
            "refreshed_through": self.refreshed_through,
            "created_at": self.created_at,
        }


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

    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock  # epoch seconds for the rating / profile tables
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
            (dims,) = c.execute("SELECT COUNT(*) FROM rating_dimensions").fetchone()
            if dims == 0:
                c.executemany(
                    "INSERT INTO rating_dimensions (key, label, low_label, high_label, position, "
                    "relative_to_value) VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (k, lb, lo, hi, i, int(rel))
                        for i, (k, lb, lo, hi, rel) in enumerate(DEFAULT_RATING_DIMENSIONS)
                    ],
                )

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

    # ---- clue ratings (solo; global, see the clue-ratings spec) --------------------------------

    def _now(self) -> float:
        return round(self._clock(), 3)

    def list_rating_dimensions(self, *, include_hidden: bool = False) -> list[RatingDimension]:
        """Dimensions in display order (``position``, then key)."""
        sql = "SELECT * FROM rating_dimensions"
        if not include_hidden:
            sql += " WHERE hidden_at IS NULL"
        with self._tx() as c:
            rows = c.execute(sql + " ORDER BY position, key").fetchall()
        return [_dimension(r) for r in rows]

    def get_rating_dimension(self, key: str) -> RatingDimension:
        with self._tx() as c:
            row = c.execute("SELECT * FROM rating_dimensions WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise StoreError(f"no rating dimension {key!r}")
        return _dimension(row)

    def set_rating_dimension(
        self,
        key: str,
        *,
        label: str | None = None,
        low_label: str | None = None,
        high_label: str | None = None,
        position: int | None = None,
        relative_to_value: bool | None = None,
    ) -> RatingDimension:
        """Create the dimension if ``key`` is new (needs ``low_label`` + ``high_label``; label
        defaults from the key, position goes last), else change only the passed fields. Either
        way a hidden dimension is shown again."""
        if not _DIMENSION_KEY.fullmatch(key):
            raise RatingError("key must be a lowercase slug: a-z, 0-9, _ (max 32, letter first)")
        fields: dict[str, Any] = {}
        for name, value in (("label", label), ("low_label", low_label), ("high_label", high_label)):
            if value is not None:
                fields[name] = _label(name, value)
        if position is not None:
            if isinstance(position, bool) or not isinstance(position, int):
                raise RatingError("position must be a whole number")
            fields["position"] = position
        if relative_to_value is not None:
            fields["relative_to_value"] = int(bool(relative_to_value))
        with self._tx() as c:
            exists = c.execute("SELECT 1 FROM rating_dimensions WHERE key = ?", (key,)).fetchone()
            if exists is None:
                if "low_label" not in fields or "high_label" not in fields:
                    raise RatingError("a new dimension needs low_label and high_label")
                fields.setdefault("label", key.replace("_", " ").capitalize())
                if "position" not in fields:
                    (top,) = c.execute(
                        "SELECT COALESCE(MAX(position), -1) FROM rating_dimensions"
                    ).fetchone()
                    fields["position"] = int(top) + 1
                fields.setdefault("relative_to_value", 0)
                self._check_label_free(c, key, fields["label"])
                cols = ["key", *fields]
                c.execute(
                    f"INSERT INTO rating_dimensions ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' for _ in cols)})",
                    [key, *fields.values()],
                )
            else:
                if "label" in fields:
                    self._check_label_free(c, key, fields["label"])
                sets = [f"{k} = ?" for k in fields] + ["hidden_at = NULL"]
                c.execute(
                    f"UPDATE rating_dimensions SET {', '.join(sets)} WHERE key = ?",
                    [*fields.values(), key],
                )
        return self.get_rating_dimension(key)

    @staticmethod
    def _check_label_free(c: sqlite3.Connection, key: str, label: str) -> None:
        """Labels are how the connector names dimensions, so no two (hidden ones included)
        may share one, ignoring case."""
        for other, other_label in c.execute(
            "SELECT key, label FROM rating_dimensions WHERE key != ?", (key,)
        ):
            if str(other_label).casefold() == label.casefold():
                raise RatingError(f"dimension {other!r} already has the label {other_label!r}")

    def hide_rating_dimension(self, key: str) -> RatingDimension:
        """Take a dimension off the phone; its ratings stay (and stay readable)."""
        with self._tx() as c:
            cur = c.execute(
                "UPDATE rating_dimensions SET hidden_at = COALESCE(hidden_at, ?) WHERE key = ?",
                (self._now(), key),
            )
            if cur.rowcount == 0:
                raise StoreError(f"no rating dimension {key!r}")
        return self.get_rating_dimension(key)

    def save_clue_rating(
        self,
        *,
        user_id: str,
        run_id: int | None,
        game_id: int | None,
        round: RatingRound,
        cat: int,
        row: int,
        snapshot: dict[str, Any],
        outcome: RatingOutcome | None,
        buzz_ms: int | None,
        scores: dict[str, int],
        note: str,
    ) -> ClueRating | None:
        """Upsert the rating of one clue in one run, or delete it when it ends up empty (no
        score and no note); returns the saved row, or None when nothing is stored.

        ``scores`` holds only moved sliders: ``SCORE_MIN..SCORE_MAX``, 0 means unset (dropped);
        keys must be active dimensions. Scores already saved for a *hidden* dimension are kept
        (the page never sends them). A re-save keeps the first ``snapshot`` and
        ``created_at``; outcome and ``buzz_ms`` follow the latest save."""
        _check_cell(round, cat, row)
        if outcome is not None and outcome not in ("right", "wrong", "unanswered"):
            raise RatingError("bad outcome")
        clean_note = _rating_note(note)
        with self._tx() as c:
            dims = {r["key"]: r["hidden_at"] for r in c.execute("SELECT * FROM rating_dimensions")}
            clean: dict[str, int] = {}
            if not isinstance(scores, dict):
                raise RatingError("scores must be an object")
            for k, v in scores.items():
                if k not in dims:
                    raise RatingError(f"unknown rating dimension {k!r}")
                if dims[k] is not None:
                    raise RatingError(f"rating dimension {k!r} is hidden")
                if isinstance(v, bool) or not isinstance(v, int) or not SCORE_MIN <= v <= SCORE_MAX:
                    raise RatingError(f"{k} must be a whole number from {SCORE_MIN} to {SCORE_MAX}")
                if v != 0:
                    clean[k] = v
            old = None
            if run_id is not None:
                old = c.execute(
                    "SELECT * FROM clue_ratings WHERE run_id = ? AND round = ? AND cat = ? "
                    "AND row = ?",
                    (run_id, round, cat, row),
                ).fetchone()
            if old is not None:
                kept = json.loads(old["scores"])
                for k, v in kept.items():
                    if k in dims and dims[k] is not None:
                        clean.setdefault(k, v)  # hidden dimensions survive a re-save
            if not clean and not clean_note:
                if old is not None:
                    c.execute("DELETE FROM clue_ratings WHERE id = ?", (old["id"],))
                return None
            now = self._now()
            if old is None:
                cur = c.execute(
                    "INSERT INTO clue_ratings (user_id, run_id, game_id, round, cat, row, "
                    "snapshot, outcome, buzz_ms, scores, note, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        user_id,
                        run_id,
                        game_id,
                        round,
                        cat,
                        row,
                        json.dumps(snapshot),
                        outcome,
                        buzz_ms,
                        json.dumps(clean),
                        clean_note,
                        now,
                        now,
                    ),
                )
                rid = cur.lastrowid
            else:
                rid = old["id"]
                c.execute(
                    "UPDATE clue_ratings SET outcome = ?, buzz_ms = ?, scores = ?, note = ?, "
                    "updated_at = ? WHERE id = ?",
                    (outcome, buzz_ms, json.dumps(clean), clean_note, now, rid),
                )
            got = c.execute("SELECT * FROM clue_ratings WHERE id = ?", (rid,)).fetchone()
        return _rating(got)

    def get_clue_rating(
        self, run_id: int, user_id: str, round: str, cat: int, row: int
    ) -> ClueRating | None:
        """One of ``user_id``'s ratings in a run (someone else's: None)."""
        with self._tx() as c:
            r = c.execute(
                "SELECT * FROM clue_ratings WHERE run_id = ? AND user_id = ? AND round = ? "
                "AND cat = ? AND row = ?",
                (run_id, user_id, round, cat, row),
            ).fetchone()
        return None if r is None else _rating(r)

    def list_run_ratings(self, run_id: int, user_id: str) -> list[ClueRating]:
        """One of ``user_id``'s runs' ratings, in board order (someone else's run: empty)."""
        with self._tx() as c:
            rows = c.execute(
                "SELECT * FROM clue_ratings WHERE run_id = ? AND user_id = ? ORDER BY "
                "CASE round WHEN 'single' THEN 0 WHEN 'double' THEN 1 ELSE 2 END, cat, row",
                (run_id, user_id),
            ).fetchall()
        return [_rating(r) for r in rows]

    def list_clue_ratings(
        self,
        *,
        since: float | None = None,
        game_id: int | None = None,
        dimension: str | None = None,
        min_score: int | None = None,
        max_score: int | None = None,
        has_note: bool | None = None,
        limit: int = 100,
        cursor: str | None = None,
    ) -> tuple[list[ClueRating], str | None]:
        """Every user's ratings (taste is global), newest ``updated_at`` first, plus the cursor
        for the next page (None at the end). ``since``: only ``updated_at > since``.
        ``dimension`` alone: rated on that dimension; with ``min_score`` / ``max_score``: its
        score in that range. ``limit`` is clamped to 1..500."""
        where: list[str] = []
        args: list[Any] = []
        if since is not None:
            where.append("updated_at > ?")
            args.append(float(since))
        if game_id is not None:
            where.append("game_id = ?")
            args.append(game_id)
        if dimension is not None:
            if not _DIMENSION_KEY.fullmatch(dimension):
                raise RatingError(f"unknown rating dimension {dimension!r}")
            path = f"$.{dimension}"
            where.append("json_extract(scores, ?) IS NOT NULL")
            args.append(path)
            if min_score is not None:
                where.append("json_extract(scores, ?) >= ?")
                args += [path, min_score]
            if max_score is not None:
                where.append("json_extract(scores, ?) <= ?")
                args += [path, max_score]
        elif min_score is not None or max_score is not None:
            raise RatingError("min / max need a dimension")
        if has_note is True:
            where.append("note != ''")
        elif has_note is False:
            where.append("note = ''")
        if cursor:
            try:
                u_raw, _, i_raw = cursor.partition(":")
                cu, ci = float(u_raw), int(i_raw)
            except ValueError as e:
                raise RatingError("bad cursor") from e
            where.append("(updated_at < ? OR (updated_at = ? AND id < ?))")
            args += [cu, cu, ci]
        n = max(1, min(500, int(limit)))
        sql = "SELECT * FROM clue_ratings"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        with self._tx() as c:
            rows = c.execute(sql, [*args, n + 1]).fetchall()
        items = [_rating(r) for r in rows[:n]]
        more = len(rows) > n
        nxt = f"{items[-1].updated_at!r}:{items[-1].id}" if more and items else None
        return items, nxt

    def count_clue_ratings(self, *, since: float | None = None) -> int:
        with self._tx() as c:
            if since is None:
                (n,) = c.execute("SELECT COUNT(*) FROM clue_ratings").fetchone()
            else:
                (n,) = c.execute(
                    "SELECT COUNT(*) FROM clue_ratings WHERE updated_at > ?", (float(since),)
                ).fetchone()
        return int(n)

    def save_taste_profile(self, body: str, refreshed_through: float | None) -> TasteProfile:
        """Append a new profile version (the latest is current)."""
        if not isinstance(body, str):
            raise RatingError("body must be text")
        if len(body.encode()) > MAX_PROFILE_BYTES:
            raise RatingError(f"the profile is over {MAX_PROFILE_BYTES // 1024} KB")
        through = None if refreshed_through is None else float(refreshed_through)
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO taste_profile (body, refreshed_through, created_at) VALUES (?, ?, ?)",
                (body, through, self._now()),
            )
            row = c.execute("SELECT * FROM taste_profile WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _profile(row)

    def latest_taste_profile(self) -> TasteProfile | None:
        with self._tx() as c:
            row = c.execute("SELECT * FROM taste_profile ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else _profile(row)

    def taste_profile_history(self, limit: int = 5) -> list[TasteProfile]:
        """Profile versions, newest first (``limit`` clamped to 1..100)."""
        n = max(1, min(100, int(limit)))
        with self._tx() as c:
            rows = c.execute(
                "SELECT * FROM taste_profile ORDER BY id DESC LIMIT ?", (n,)
            ).fetchall()
        return [_profile(r) for r in rows]

    def export_ratings(self) -> dict[str, list[dict[str, Any]]]:
        """All three rating tables, oldest first (for ``mad_xix.export``)."""
        with self._tx() as c:
            dims = c.execute("SELECT * FROM rating_dimensions ORDER BY position, key").fetchall()
            ratings = c.execute("SELECT * FROM clue_ratings ORDER BY id").fetchall()
            profiles = c.execute("SELECT * FROM taste_profile ORDER BY id").fetchall()
        return {
            "rating_dimensions": [_dimension(r).to_dict() for r in dims],
            "clue_ratings": [_rating(r).to_dict() for r in ratings],
            "taste_profile": [_profile(r).to_dict() for r in profiles],
        }

    def import_ratings(self, data: Mapping[str, Any]) -> dict[str, int]:
        """Load an ``export_ratings``-shaped dict (all or nothing). Dimensions merge by key
        (the export's fields win); ratings are inserted with ``run_id`` / ``game_id`` NULL,
        skipping any already present (same ``created_at, round, cat, row`` and snapshot clue);
        profile versions are appended in order, skipping one already present (same
        ``created_at`` and body). Returns how many rows of each were added/updated."""
        counts = {"rating_dimensions": 0, "clue_ratings": 0, "taste_profile": 0}
        try:
            dims = list(data.get("rating_dimensions") or [])
            ratings = list(data.get("clue_ratings") or [])
            profiles = list(data.get("taste_profile") or [])
            with self._tx() as c:
                for d in dims:
                    key = str(d["key"])
                    if not _DIMENSION_KEY.fullmatch(key):
                        raise RatingError(f"bad dimension key {key!r}")
                    hidden = d.get("hidden_at")
                    c.execute(
                        "INSERT INTO rating_dimensions (key, label, low_label, high_label, "
                        "position, relative_to_value, hidden_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT (key) DO UPDATE SET label = excluded.label, "
                        "low_label = excluded.low_label, high_label = excluded.high_label, "
                        "position = excluded.position, "
                        "relative_to_value = excluded.relative_to_value, "
                        "hidden_at = excluded.hidden_at",
                        (
                            key,
                            _label("label", d["label"]),
                            _label("low_label", d["low_label"]),
                            _label("high_label", d["high_label"]),
                            int(d["position"]),
                            int(bool(d.get("relative_to_value", False))),
                            None if hidden is None else float(hidden),
                        ),
                    )
                    counts["rating_dimensions"] += 1
                for r in ratings:
                    rnd, cat, row = r["round"], r["cat"], r["row"]
                    _check_cell(rnd, cat, row)
                    snapshot = dict(r.get("snapshot") or {})
                    created = float(r["created_at"])
                    dup = c.execute(
                        "SELECT 1 FROM clue_ratings WHERE created_at = ? AND round = ? "
                        "AND cat = ? AND row = ? AND json_extract(snapshot, '$.clue') IS ?",
                        (created, rnd, cat, row, snapshot.get("clue")),
                    ).fetchone()
                    if dup is not None:
                        continue
                    outcome = r.get("outcome")
                    if outcome is not None and outcome not in ("right", "wrong", "unanswered"):
                        raise RatingError("bad outcome")
                    scores = {str(k): int(v) for k, v in dict(r.get("scores") or {}).items()}
                    buzz = r.get("buzz_ms")
                    c.execute(
                        "INSERT INTO clue_ratings (user_id, run_id, game_id, round, cat, row, "
                        "snapshot, outcome, buzz_ms, scores, note, created_at, updated_at) "
                        "VALUES (?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            str(r.get("user_id", "")),
                            rnd,
                            cat,
                            row,
                            json.dumps(snapshot),
                            outcome,
                            None if buzz is None else int(buzz),
                            json.dumps(scores),
                            _rating_note(r.get("note", "")),
                            created,
                            float(r.get("updated_at", created)),
                        ),
                    )
                    counts["clue_ratings"] += 1
                for pr in sorted(profiles, key=lambda x: int(x.get("version", 0))):
                    body = str(pr["body"])
                    created = float(pr["created_at"])
                    dup = c.execute(
                        "SELECT 1 FROM taste_profile WHERE created_at = ? AND body = ?",
                        (created, body),
                    ).fetchone()
                    if dup is not None:
                        continue
                    through = pr.get("refreshed_through")
                    c.execute(
                        "INSERT INTO taste_profile (body, refreshed_through, created_at) "
                        "VALUES (?, ?, ?)",
                        (body, None if through is None else float(through), created),
                    )
                    counts["taste_profile"] += 1
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            if isinstance(e, RatingError):
                raise
            raise RatingError(f"bad ratings export: {e}") from e
        return counts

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


def _dimension(r: sqlite3.Row) -> RatingDimension:
    return RatingDimension(
        key=str(r["key"]),
        label=str(r["label"]),
        low_label=str(r["low_label"]),
        high_label=str(r["high_label"]),
        position=int(r["position"]),
        relative_to_value=bool(r["relative_to_value"]),
        hidden_at=None if r["hidden_at"] is None else float(r["hidden_at"]),
    )


def _rating(r: sqlite3.Row) -> ClueRating:
    return ClueRating(
        id=int(r["id"]),
        user_id=str(r["user_id"]),
        run_id=None if r["run_id"] is None else int(r["run_id"]),
        game_id=None if r["game_id"] is None else int(r["game_id"]),
        round=r["round"],
        cat=int(r["cat"]),
        row=int(r["row"]),
        snapshot=dict(json.loads(r["snapshot"])),
        outcome=r["outcome"],
        buzz_ms=None if r["buzz_ms"] is None else int(r["buzz_ms"]),
        scores={str(k): int(v) for k, v in json.loads(r["scores"]).items()},
        note=str(r["note"]),
        created_at=float(r["created_at"]),
        updated_at=float(r["updated_at"]),
    )


def _profile(r: sqlite3.Row) -> TasteProfile:
    return TasteProfile(
        version=int(r["id"]),
        body=str(r["body"]),
        refreshed_through=None if r["refreshed_through"] is None else float(r["refreshed_through"]),
        created_at=float(r["created_at"]),
    )


def _label(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RatingError(f"{name} can't be blank")
    text = " ".join(value.split())
    if len(text) > MAX_DIMENSION_LABEL:
        raise RatingError(f"{name} is over {MAX_DIMENSION_LABEL} characters")
    return text


def _rating_note(note: object) -> str:
    if note is None:
        return ""
    if not isinstance(note, str):
        raise RatingError("note must be text")
    text = note.strip()
    if len(text) > MAX_RATING_NOTE:
        raise RatingError(f"the note is over {MAX_RATING_NOTE} characters")
    return text


def _check_cell(round_name: object, cat: object, row: object) -> None:
    if round_name not in ("single", "double", "final"):
        raise RatingError("bad round")
    if isinstance(cat, bool) or isinstance(row, bool):
        raise RatingError("bad cell")
    if not isinstance(cat, int) or not isinstance(row, int):
        raise RatingError("bad cell")
    if round_name == "final":
        if (cat, row) != (0, 0):
            raise RatingError("the Final is cat 0, row 0")
    elif not (0 <= cat < NUM_CATEGORIES and 0 <= row < NUM_ROWS):
        raise RatingError("no such clue")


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
