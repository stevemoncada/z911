"""The game's asyncio web app (Starlette on uvicorn): pages, static assets, ``/ws``.

One process serves everything game-side behind CloudFront: ``/mad-xix*`` pages and static files,
the ``/ws`` WebSocket (see ``mad_xix.hub`` for the protocol), and later the MCP clue editor
(mount it in ``create_app`` at ``/mcp`` plus ``/.well-known/oauth-*``; it can reach the live
game through ``app.state.active``).

Configuration (env, read by ``config_from_env``):

- ``MAD_XIX_HOST_PIN`` (required) — PIN the host page must present on each connection.
- ``MAD_XIX_DB`` — SQLite path (default ``mad_xix.db`` in the working directory).
- ``MAD_XIX_BIND`` / ``MAD_XIX_PORT`` — listen address (default ``127.0.0.1:8911``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .clock import AsyncioScheduler, Scheduler
from .content import TEAMS
from .hub import Hub
from .store import ActiveGame, GameStore, open_active_engine

log = logging.getLogger("mad_xix.server")

WEB_DIR = Path(__file__).parent / "web"
PAGES_DIR = WEB_DIR / "pages"
STATIC_DIR = WEB_DIR / "static"

PAGES = {
    "/mad-xix": "chooser.html",
    "/mad-xix/board": "board.html",
    "/mad-xix/host": "host.html",
    "/mad-xix/play": "play.html",
}

DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8911
DEFAULT_DB = "mad_xix.db"


@dataclass(frozen=True)
class Config:
    host_pin: str
    db_path: str = DEFAULT_DB
    bind: str = DEFAULT_BIND
    port: int = DEFAULT_PORT


def config_from_env() -> Config:
    pin = os.environ.get("MAD_XIX_HOST_PIN", "").strip()
    if not pin:
        raise SystemExit("MAD_XIX_HOST_PIN is not set (the host page's PIN)")
    return Config(
        host_pin=pin,
        db_path=os.environ.get("MAD_XIX_DB", DEFAULT_DB),
        bind=os.environ.get("MAD_XIX_BIND", DEFAULT_BIND),
        port=int(os.environ.get("MAD_XIX_PORT", str(DEFAULT_PORT))),
    )


def create_app(
    config: Config, *, scheduler_factory: Callable[[], Scheduler] = AsyncioScheduler
) -> Starlette:
    """Build the app. The engine boots in the lifespan hook (event loop running)."""

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        store = GameStore(config.db_path)
        active = open_active_engine(store, scheduler_factory())
        hub = Hub(lambda: active.engine, config.host_pin)
        unsubscribe = hub.attach(active.engine)
        app.state.store = store
        app.state.active = active
        app.state.hub = hub
        log.info("MAD XIX game %s loaded from %s", active.game_id, config.db_path)
        try:
            yield
        finally:
            unsubscribe()
            for conn in list(hub.connections):
                hub.disconnect(conn)
            store.close()

    routes: list[BaseRoute] = [Route(path, _page(name)) for path, name in PAGES.items()]
    routes += [
        Route("/mad-xix/healthz", _healthz),
        Route("/mad-xix/teams", _teams),
        Mount("/mad-xix/static", app=StaticFiles(directory=STATIC_DIR), name="static"),
        WebSocketRoute("/ws", _ws),
    ]
    return Starlette(routes=routes, lifespan=lifespan)


def app_from_env() -> Starlette:
    """Factory for ``uvicorn --factory mad_xix.server:app_from_env``."""
    return create_app(config_from_env())


# ---- HTTP ------------------------------------------------------------------------------------


def _page(name: str) -> Callable[[Request], Response]:
    path = PAGES_DIR / name

    def endpoint(_request: Request) -> Response:
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    return endpoint


def _healthz(request: Request) -> Response:
    active: ActiveGame = request.app.state.active
    hub: Hub = request.app.state.hub
    return JSONResponse(
        {"ok": True, "game_id": active.game_id, "seq": active.engine.state.seq}
        | {"connections": len(hub.connections)}
    )


def _teams(request: Request) -> Response:
    """Team ids + display names, for the player page's team picker (before it says hello)."""
    game = request.app.state.active.engine.game
    return JSONResponse(
        {"teams": [{"id": t, "name": game.team_name(t)} for t in TEAMS]},
        headers={"Cache-Control": "no-cache"},
    )


# ---- WebSocket -------------------------------------------------------------------------------


async def _ws(websocket: WebSocket) -> None:
    hub: Hub = websocket.app.state.hub
    await websocket.accept()
    conn = hub.connect()

    async def write() -> None:
        with contextlib.suppress(Exception):  # a failed send means the socket is gone
            await hub.drain(conn, websocket.send_text)
        # The hub ended this connection (or the client left): stop queueing and close the socket
        # so the reader loop ends too.
        hub.disconnect(conn)
        with contextlib.suppress(Exception):
            await websocket.close()

    writer = asyncio.create_task(write())
    try:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                break
            text = msg.get("text")
            if text is None:  # binary frame: size is capped by uvicorn's ws_max_size
                text = (msg.get("bytes") or b"").decode("utf-8", errors="replace")
            hub.handle_text(conn, text)
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("websocket reader failed")
    finally:
        hub.disconnect(conn)
        with contextlib.suppress(Exception):
            await writer
        if websocket.application_state != WebSocketState.DISCONNECTED:
            with contextlib.suppress(Exception):
                await websocket.close()


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = config_from_env()
    uvicorn.run(
        create_app(config),
        host=config.bind,
        port=config.port,
        ws_max_size=64 * 1024,
        proxy_headers=False,  # nothing uses the client IP; don't trust X-Forwarded-*
    )
