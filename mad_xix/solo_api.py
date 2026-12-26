"""Solitaire HTTP JSON API (Z91-1054) under ``/mad-xix/solo/api``; engine in ``mad_xix.solo``.

Request/response only: no hub, no WebSocket, never touches the party game's live state.

- ``GET  /mad-xix/solo/api/games`` → ``{games: [{id, name, ready, problems, active_run,
  finished}]}`` (``problems`` = the ``Game.validate()`` lines, empty when ready; ``active_run`` =
  this user's unfinished run ``{id, score, updated_at}`` or null; ``finished`` = their finished
  runs of it, newest first ``[{id, score, finished_at}]``).
- ``POST /mad-xix/solo/api/runs {game_id, replace?}`` → 201 run payload. 409 ``{error,
  active_run}`` when an unfinished run of that game exists and ``replace`` isn't true (with it,
  the old run is marked abandoned). 400 when the game isn't ready, 404 for an unknown game.
- ``GET  /mad-xix/solo/api/runs/{id}`` → run payload (settled first; persisted if that changed
  anything).
- ``POST /mad-xix/solo/api/runs/{id}/action {type, ...}`` → run payload (+ ``buzz`` for a buzz);
  an illegal action → 400 ``{error, run, view}`` with nothing changed beyond the settle (which is
  persisted). Abandoned runs → 409.
- ``POST /mad-xix/solo/api/runs/{id}/abandon`` → run payload (status ``abandoned``); a finished
  run → 409.
- ``GET/PUT /mad-xix/solo/api/settings`` → ``{settings, limits}``; PUT takes a partial object,
  merged over the saved settings and validated strictly (400 on any bad key/value).
- ``GET  /mad-xix/solo/api/rating-dimensions`` → ``{dimensions: [...]}`` (active ones, in order).
- ``GET  /mad-xix/solo/api/runs/{id}/ratings`` → ``{ratings, clues}``: this run's ratings
  (``{round, cat, row, scores, note, outcome, updated_at}``; scores of hidden dimensions left
  out) and its played clues in board order, then the Final once revealed (``{round, cat, row,
  category_title, value, daily_double, outcome, revealed, rated}`` + ``clue``/``response`` only
  when revealed in the run). Outcomes use the rating words (``right``/``wrong``/``unanswered``).
- ``PUT  /mad-xix/solo/api/runs/{id}/ratings {round, cat, row, scores?, note?}`` → ``{rating}``
  (null when it ended up empty and was deleted). The snapshot (the run's revealed copy +
  ``game_name``), outcome and ``buzz_ms`` are built here, never taken from the page. 400 for a
  clue not revealed in this run or a bad key/value; abandoned runs → 409.

Run payload: ``{run: {id, game_id, game_name, status, created_at, updated_at, finished_at},
view: SoloRun.view()}``. Views carry ``response``/``note`` only once revealed in that run.

Auth: the host session cookie with an allowlisted id (``MAD_XIX_HOST_USERS``): 401 signed out,
403 not allowlisted. Runs are keyed by the Clerk ``sub``: another user's run is a plain 404.
POST/PUT refuse cross-site requests (403, same check as logout). One in-process lock per run id
around load → settle → apply → save (prod is a single uvicorn process).
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from .auth import AuthConfig, read_session, same_origin
from .content import NUM_CATEGORIES, NUM_ROWS, clue_value
from .engine import GameError, cell_key
from .solo import (
    RATING_OUTCOMES,
    SOLO_SETTING_LIMITS,
    Clock,
    RoundName,
    SoloRun,
    validate_solo_settings,
)
from .store import (
    ClueRating,
    GameStore,
    RatingError,
    SoloRunConflict,
    SoloRunRecord,
    StoreError,
)
from .version import CLIENT

API = "/mad-xix/solo/api"
MAX_BODY = 8 * 1024
NO_STORE = {"Cache-Control": "no-store", "X-MadXix-Client": CLIENT}

Handler = Callable[[Request, str], Awaitable[Response]]


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


def _json(body: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=NO_STORE)


class SoloApi:
    def __init__(self, auth: AuthConfig, *, now: Clock = time.time) -> None:
        self.auth = auth
        self.now = now
        self._locks: dict[int, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def routes(self) -> list[BaseRoute]:
        return [
            Route(f"{API}/games", self._guard(self.games)),
            Route(f"{API}/runs", self._guard(self.create_run, write=True), methods=["POST"]),
            Route(f"{API}/runs/{{run_id:int}}", self._guard(self.get_run)),
            Route(
                f"{API}/runs/{{run_id:int}}/action",
                self._guard(self.action, write=True),
                methods=["POST"],
            ),
            Route(
                f"{API}/runs/{{run_id:int}}/abandon",
                self._guard(self.abandon, write=True),
                methods=["POST"],
            ),
            Route(f"{API}/rating-dimensions", self._guard(self.rating_dimensions)),
            Route(
                f"{API}/runs/{{run_id:int}}/ratings", self._guard(self.get_ratings), methods=["GET"]
            ),
            Route(
                f"{API}/runs/{{run_id:int}}/ratings",
                self._guard(self.put_rating, write=True),
                methods=["PUT"],
            ),
            Route(f"{API}/settings", self._guard(self.get_settings), methods=["GET"]),
            Route(f"{API}/settings", self._guard(self.put_settings, write=True), methods=["PUT"]),
        ]

    # ---- plumbing --------------------------------------------------------------------------

    def _guard(self, handler: Handler, *, write: bool = False) -> Callable[[Request], Any]:
        async def endpoint(request: Request) -> Response:
            if write and not same_origin(request.headers):
                return _json({"error": "cross-site request"}, 403)
            session = read_session(self.auth, request.cookies)
            if session is None:
                return _json({"error": "sign in first"}, 401)
            if not self.auth.allowed(session.user_id):
                return _json({"error": "not authorized"}, 403)
            try:
                return await handler(request, session.user_id)
            except ApiError as e:
                return _json({"error": e.message, **e.extra}, e.status)

        return endpoint

    def _lock(self, run_id: int) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(run_id, threading.Lock())

    @staticmethod
    def _store(request: Request) -> GameStore:
        store: GameStore = request.app.state.store
        return store

    @staticmethod
    async def _body(request: Request) -> dict[str, Any]:
        # Never buffer more than the cap: refuse on Content-Length, then count while streaming
        # (a chunked upload has no Content-Length).
        length = request.headers.get("content-length")
        if length is not None:
            if not length.isdigit():
                raise ApiError(400, "bad Content-Length")
            if int(length) > MAX_BODY:
                raise ApiError(413, "request too large")
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_BODY:
                raise ApiError(413, "request too large")
            chunks.append(chunk)
        raw = b"".join(chunks)
        try:
            body = json.loads(raw or b"{}")
        except ValueError as e:
            raise ApiError(400, "body must be JSON") from e
        if not isinstance(body, dict):
            raise ApiError(400, "body must be a JSON object")
        return body

    @staticmethod
    def _record(store: GameStore, run_id: int, user: str) -> SoloRunRecord:
        try:
            return store.get_solo_run(run_id, user)
        except StoreError as e:
            raise ApiError(404, "no such run") from e

    def _engine(self, store: GameStore, rec: SoloRunRecord, user: str) -> SoloRun:
        return SoloRun.restore(
            store.get_game(rec.game_id),
            rec.state,
            settings=store.load_solo_settings(user),
            now=self.now,
        )

    @staticmethod
    def _save(store: GameStore, rec: SoloRunRecord, user: str, run: SoloRun) -> None:
        try:
            store.save_solo_run(rec.id, user, run.snapshot(), finished=run.finished)
        except SoloRunConflict as e:
            raise ApiError(409, str(e)) from e
        except StoreError as e:  # abandoned meanwhile
            raise ApiError(409, str(e)) from e

    @staticmethod
    def _payload(store: GameStore, run_id: int, user: str, run: SoloRun) -> dict[str, Any]:
        rec = store.get_solo_run(run_id, user)  # fresh status/timestamps after a save
        names = {g.id: g.name for g in store.list_games()}
        return {
            "run": {
                "id": rec.id,
                "game_id": rec.game_id,
                "game_name": names.get(rec.game_id, ""),
                "status": rec.status,
                "created_at": rec.created_at,
                "updated_at": rec.updated_at,
                "finished_at": rec.finished_at,
            },
            "view": run.view(),
        }

    # ---- endpoints -------------------------------------------------------------------------

    async def games(self, request: Request, user: str) -> Response:
        store = self._store(request)
        runs = store.list_solo_runs(user)
        out = []
        for info in store.list_games():
            problems = store.get_game(info.id).validate()
            mine = [r for r in runs if r.game_id == info.id]
            active = next((r for r in mine if r.status == "active"), None)
            out.append(
                {
                    "id": info.id,
                    "name": info.name,
                    "ready": not problems,
                    "problems": problems,
                    "active_run": None
                    if active is None
                    else {"id": active.id, "score": active.score, "updated_at": active.updated_at},
                    "finished": [
                        {"id": r.id, "score": r.score, "finished_at": r.finished_at}
                        for r in mine
                        if r.status == "finished"
                    ],
                }
            )
        return _json({"games": out})

    async def create_run(self, request: Request, user: str) -> Response:
        body = await self._body(request)
        game_id, replace = body.get("game_id"), body.get("replace", False)
        if type(game_id) is not int or not isinstance(replace, bool):
            raise ApiError(400, "game_id must be an integer and replace true or false")
        store = self._store(request)
        try:
            game = store.get_game(game_id)
        except StoreError as e:
            raise ApiError(404, "no such game") from e
        try:
            run = SoloRun.new(game, settings=store.load_solo_settings(user), now=self.now)
        except GameError as e:
            raise ApiError(400, str(e)) from e
        try:
            run_id = store.create_solo_run(user, game_id, run.snapshot(), replace=replace)
        except SoloRunConflict as e:
            raise ApiError(409, str(e), active_run=store.active_solo_run(user, game_id)) from e
        except StoreError as e:  # the game was deleted in between
            raise ApiError(404, "no such game") from e
        return _json(self._payload(store, run_id, user, run), 201)

    async def get_run(self, request: Request, user: str) -> Response:
        run_id = int(request.path_params["run_id"])
        store = self._store(request)
        with self._lock(run_id):
            rec = self._record(store, run_id, user)
            run = self._engine(store, rec, user)
            if rec.status != "abandoned" and run.settle():
                self._save(store, rec, user, run)
            return _json(self._payload(store, run_id, user, run))

    async def action(self, request: Request, user: str) -> Response:
        run_id = int(request.path_params["run_id"])
        body = await self._body(request)
        store = self._store(request)
        with self._lock(run_id):
            rec = self._record(store, run_id, user)
            if rec.status == "abandoned":
                raise ApiError(409, "that run was abandoned")
            run = self._engine(store, rec, user)
            settled = run.settle()
            try:
                buzz = run.apply(body)
            except GameError as e:
                if settled:  # the settle may have moved the clue on: keep it
                    self._save(store, rec, user, run)
                raise ApiError(400, str(e), **self._payload(store, run_id, user, run)) from e
            self._save(store, rec, user, run)
            out = self._payload(store, run_id, user, run)
            if buzz is not None:
                out["buzz"] = str(buzz)
            return _json(out)

    async def abandon(self, request: Request, user: str) -> Response:
        run_id = int(request.path_params["run_id"])
        store = self._store(request)
        with self._lock(run_id):
            rec = self._record(store, run_id, user)
            if rec.status == "finished":
                raise ApiError(409, "that run is already finished")
            if rec.status == "active":
                store.abandon_solo_run(run_id, user)
            return _json(self._payload(store, run_id, user, self._engine(store, rec, user)))

    async def get_settings(self, request: Request, user: str) -> Response:
        return _json(self._settings_body(self._store(request).load_solo_settings(user)))

    async def put_settings(self, request: Request, user: str) -> Response:
        body = await self._body(request)
        store = self._store(request)
        try:
            settings = validate_solo_settings({**store.load_solo_settings(user), **body})
        except GameError as e:
            raise ApiError(400, str(e)) from e
        store.save_solo_settings(user, settings)
        return _json(self._settings_body(settings))

    @staticmethod
    def _settings_body(settings: dict[str, Any]) -> dict[str, Any]:
        limits = {
            k: {"default": lim.default, "min": lim.min, "max": lim.max, "step": lim.step}
            for k, lim in SOLO_SETTING_LIMITS.items()
        }
        return {"settings": settings, "limits": limits}

    # ---- clue ratings (spec: 2026-12-24-solo-clue-ratings-design.md) ------------------------

    async def rating_dimensions(self, request: Request, user: str) -> Response:
        dims = self._store(request).list_rating_dimensions()
        return _json({"dimensions": [d.to_dict() for d in dims]})

    def _settled(self, store: GameStore, rec: SoloRunRecord, user: str) -> SoloRun:
        """The run with expired deadlines applied (saved if that changed anything), so a clue
        the buzz window ran out on counts as revealed."""
        run = self._engine(store, rec, user)
        if rec.status != "abandoned" and run.settle():
            self._save(store, rec, user, run)
        return run

    @staticmethod
    def _rating_out(r: ClueRating, visible: set[str]) -> dict[str, Any]:
        return {
            "round": r.round,
            "cat": r.cat,
            "row": r.row,
            "scores": {k: v for k, v in r.scores.items() if k in visible},
            "note": r.note,
            "outcome": r.outcome,
            "updated_at": r.updated_at,
        }

    async def get_ratings(self, request: Request, user: str) -> Response:
        run_id = int(request.path_params["run_id"])
        store = self._store(request)
        with self._lock(run_id):
            rec = self._record(store, run_id, user)
            run = self._settled(store, rec, user)
        visible = {d.key for d in store.list_rating_dimensions()}
        ratings = store.list_run_ratings(run_id, user)
        rated = {(r.round, r.cat, r.row) for r in ratings}
        played = run.state.played
        clues: list[dict[str, Any]] = []
        cells: list[tuple[RoundName, int, int]] = [
            (rid, cat, row)
            for rid in ("single", "double")
            for cat in range(NUM_CATEGORIES)
            for row in range(NUM_ROWS)
            if cell_key(rid, cat, row) in played
        ]
        for rid, cat, row in [*cells, ("final", 0, 0)]:
            got = run.revealed_clue(rid, cat, row)
            if got is None:
                if rid == "final":
                    continue  # the Final is listed once revealed
                cell = played[cell_key(rid, cat, row)]
                item: dict[str, Any] = {
                    "round": rid,
                    "cat": cat,
                    "row": row,
                    "category_title": run.game.round(rid).categories[cat].title,
                    "value": clue_value(rid, row),
                    "daily_double": cell_key(rid, cat, row) in run.state.daily_doubles.get(rid, []),
                    "outcome": RATING_OUTCOMES.get(cell.outcome or ""),
                    "revealed": False,
                }
            else:
                item = {
                    "round": rid,
                    "cat": cat,
                    "row": row,
                    "category_title": got["category_title"],
                    "value": got["value"],
                    "daily_double": got["daily_double"],
                    "outcome": RATING_OUTCOMES.get(got["outcome"] or ""),
                    "revealed": True,
                    "clue": got["clue"],
                    "response": got["response"],
                }
            item["rated"] = (rid, cat, row) in rated
            clues.append(item)
        return _json({"ratings": [self._rating_out(r, visible) for r in ratings], "clues": clues})

    async def put_rating(self, request: Request, user: str) -> Response:
        run_id = int(request.path_params["run_id"])
        body = await self._body(request)
        rid, cat, row = body.get("round"), body.get("cat"), body.get("row")
        if rid not in ("single", "double", "final") or type(cat) is not int or type(row) is not int:
            raise ApiError(400, "round must be single, double or final and cat/row integers")
        store = self._store(request)
        with self._lock(run_id):
            rec = self._record(store, run_id, user)
            if rec.status == "abandoned":
                raise ApiError(409, "that run was abandoned")
            if "scores" not in body or "note" not in body:
                raise ApiError(400, "send the whole rating: scores and note (the PUT replaces it)")
            scores, note = body["scores"], body["note"]
            if not isinstance(scores, dict):
                raise ApiError(400, "scores must be an object")
            run = self._settled(store, rec, user)
            got = run.revealed_clue(rid, cat, row)
            if got is None:
                raise ApiError(400, "that clue hasn't been revealed in this run")
            names = {g.id: g.name for g in store.list_games()}
            snapshot = {
                "game_name": names.get(rec.game_id, ""),
                "round": rid,
                **{
                    k: got[k]
                    for k in (
                        "category_title",
                        "category_intro",
                        "value",
                        "daily_double",
                        "wager",
                        "clue",
                        "response",
                        "note",
                    )
                },
            }
            outcome = RATING_OUTCOMES.get(got["outcome"] or "")
            try:
                saved = store.save_clue_rating(
                    user_id=user,
                    run_id=run_id,
                    game_id=rec.game_id,
                    round=rid,
                    cat=cat,
                    row=row,
                    snapshot=snapshot,
                    outcome=outcome,  # type: ignore[arg-type]
                    buzz_ms=got["buzz_ms"],
                    scores=scores,
                    note=note,
                )
            except RatingError as e:
                raise ApiError(400, str(e)) from e
        visible = {d.key for d in store.list_rating_dimensions()}
        return _json({"rating": None if saved is None else self._rating_out(saved, visible)})
