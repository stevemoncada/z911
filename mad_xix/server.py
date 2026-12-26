"""The game's asyncio web app (Starlette on uvicorn): pages, static assets, ``/ws``.

One process serves everything game-side behind CloudFront: ``/mad-xix*`` pages and static files,
the ``/ws`` WebSocket (see ``mad_xix.hub`` for the protocol), host sign-in under
``/mad-xix/auth/*`` and the MCP clue editor at ``/mcp`` plus ``/.well-known/oauth-*`` (see
``mad_xix.auth`` and ``mad_xix.editor``).

Configuration (env, read by ``config_from_env``; a ``.env`` file in the working directory is
loaded first for local dev, without overriding variables already set):

- ``CLERK_PUBLISHABLE_KEY`` / ``CLERK_SECRET_KEY`` (required) — Ayla's Clerk instance.
- ``MAD_XIX_OAUTH_CLIENT_ID`` / ``MAD_XIX_OAUTH_CLIENT_SECRET`` (required) — the Clerk OAuth
  application used for host sign-in ("MAD XIX host sign-in").
- ``MAD_XIX_SESSION_SECRET`` (required) — HMAC key for the host session cookie.
- ``MAD_XIX_HOST_USERS`` — comma-separated Clerk user ids allowed to host and use the MCP tools.
  Empty means nobody (the denied user id is logged, to copy in).
- ``MAD_XIX_PUBLIC_URL`` — origin users reach (default ``http://<bind>:<port>``); drives the
  OAuth redirect URI, the MCP resource URL and the cookie ``Secure`` flag.
- ``MAD_XIX_DB`` — SQLite path (default ``mad_xix.db`` in the working directory).
- ``MAD_XIX_BIND`` / ``MAD_XIX_PORT`` — listen address (default ``127.0.0.1:8911``).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import logging
import mimetypes
import os
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from html import escape
from pathlib import Path

import httpx
import segno
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import BaseRoute, Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from .auth import (
    MIN_SESSION_SECRET,
    AuthConfig,
    HostLogin,
    McpAuth,
    TokenVerifier,
    WellKnown,
    clerk_frontend_api,
    host_user_from_cookies,
    parse_user_list,
    read_session,
)
from .clock import AsyncioScheduler, Scheduler
from .content import TEAMS, apply_team_names
from .editor import build_editor
from .hub import Hub
from .solo import Clock
from .solo_api import SoloApi
from .store import ActiveGame, GameStore, open_active_engine
from .theme import expand_theme, theme_css
from .version import BUILD, CLIENT

log = logging.getLogger("mad_xix.server")
# Some hosts' mime tables (AL2023) lack woff2; StaticFiles would serve the TV font as octet-stream.
mimetypes.add_type("font/woff2", ".woff2")
# Same for custom sound files (Z91-1031): an unknown type would make some browsers refuse to decode.
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/wav", ".wav")

WEB_DIR = Path(__file__).parent / "web"
PAGES_DIR = WEB_DIR / "pages"
STATIC_DIR = WEB_DIR / "static"
# Optional custom sound files, one per cue (Z91-1031; spec in docs/sound-cues.md). Served at
# /mad-xix/static/audio/ and listed by /mad-xix/audio; a cue without a file keeps its synth sound.
AUDIO_DIR = STATIC_DIR / "audio"
AUDIO_CUES = (
    "whoosh",
    "dailyDouble",
    "buzzersOpen",
    "buzz",
    "right",
    "wrong",
    "timesUp",
    "think",
    "fanfare",
    "phone-won",
    "phone-early",
    "phone-miss",
)
AUDIO_EXTS = (".m4a", ".mp3", ".wav")  # preference order when a cue has several files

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
    auth: AuthConfig
    db_path: str = DEFAULT_DB
    bind: str = DEFAULT_BIND
    port: int = DEFAULT_PORT


REQUIRED_ENV = (
    "CLERK_PUBLISHABLE_KEY",
    "CLERK_SECRET_KEY",
    "MAD_XIX_OAUTH_CLIENT_ID",
    "MAD_XIX_OAUTH_CLIENT_SECRET",
    "MAD_XIX_SESSION_SECRET",
)


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal ``KEY=value`` loader for local dev; real env vars win."""
    p = Path(path)
    if not p.is_file():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.removeprefix("export ").strip()
        os.environ.setdefault(key, value.strip().strip("'\""))


def config_from_env() -> Config:
    load_dotenv()
    env = {k: os.environ.get(k, "").strip() for k in REQUIRED_ENV}
    missing = [k for k, v in env.items() if not v]
    if missing:
        raise SystemExit(f"missing env: {', '.join(missing)} (see CLAUDE.md 'Game server')")
    try:
        clerk_frontend_api(env["CLERK_PUBLISHABLE_KEY"])
    except ValueError as e:
        raise SystemExit(str(e)) from e
    if len(env["MAD_XIX_SESSION_SECRET"].encode()) < MIN_SESSION_SECRET:
        raise SystemExit(f"MAD_XIX_SESSION_SECRET must be at least {MIN_SESSION_SECRET} bytes")
    bind = os.environ.get("MAD_XIX_BIND", DEFAULT_BIND)
    port = int(os.environ.get("MAD_XIX_PORT", str(DEFAULT_PORT)))
    public_url = os.environ.get("MAD_XIX_PUBLIC_URL", "").strip() or f"http://{bind}:{port}"
    users = parse_user_list(os.environ.get("MAD_XIX_HOST_USERS", ""))
    if not users:
        log.warning("MAD_XIX_HOST_USERS is empty: nobody can host or use the MCP tools")
    return Config(
        auth=AuthConfig(
            publishable_key=env["CLERK_PUBLISHABLE_KEY"],
            secret_key=env["CLERK_SECRET_KEY"],
            oauth_client_id=env["MAD_XIX_OAUTH_CLIENT_ID"],
            oauth_client_secret=env["MAD_XIX_OAUTH_CLIENT_SECRET"],
            session_secret=env["MAD_XIX_SESSION_SECRET"],
            public_url=public_url.rstrip("/"),
            host_users=users,
        ),
        db_path=os.environ.get("MAD_XIX_DB", DEFAULT_DB),
        bind=bind,
        port=port,
    )


def create_app(
    config: Config,
    *,
    scheduler_factory: Callable[[], Scheduler] = AsyncioScheduler,
    http_factory: Callable[[], httpx.AsyncClient] = lambda: httpx.AsyncClient(timeout=10.0),
    solo_clock: Clock = time.time,
) -> Starlette:
    """Build the app. The engine boots in the lifespan hook (event loop running).

    ``http_factory`` makes the outbound client used to talk to Clerk (tests inject a mock);
    ``solo_clock`` is the wall clock solo runs use for their deadlines (tests inject a fake).
    """
    holder: dict[str, httpx.AsyncClient] = {}

    def http() -> httpx.AsyncClient:
        if "client" not in holder:
            holder["client"] = http_factory()
        return holder["client"]

    editor = build_editor(lambda: app.state.active)
    # Builds the session manager. Stateless + JSON: every tool is request/response. Host-header
    # (DNS rebinding) checks are off: every request needs a Clerk bearer token anyway.
    editor.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    mcp_app = McpAuth(
        StreamableHTTPASGIApp(editor.session_manager),
        config.auth,
        TokenVerifier(config.auth, http),
    )
    login = HostLogin(config.auth, http)
    well_known = WellKnown(config.auth, http)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        store = GameStore(config.db_path)
        active = open_active_engine(store, scheduler_factory())
        hub = Hub(
            lambda: active.engine,
            set_team_names=lambda names: active.edit_content(lambda g: apply_team_names(g, names)),
            switch_game=active.switch,
            list_games=lambda: [
                {"id": g.id, "name": g.name, "active": g.active} for g in store.list_games()
            ],
        )
        unsubscribe = hub.attach(active.engine)
        app.state.store = store
        app.state.active = active
        app.state.hub = hub
        app.state.auth = config.auth
        log.info("MAD XIX game %s loaded from %s", active.game_id, config.db_path)
        try:
            async with editor.session_manager.run():
                yield
        finally:
            unsubscribe()
            for conn in list(hub.connections):
                hub.disconnect(conn)
            store.close()
            if "client" in holder:
                await holder.pop("client").aclose()

    prm = well_known.protected_resource
    routes: list[BaseRoute] = [
        Route(path, _page(name, auth=config.auth)) for path, name in PAGES.items()
    ]
    routes += [
        # Solo page shell: unthemed (the page applies its run's game theme from the view).
        Route("/mad-xix/solo", _page("solo.html", themed=False)),
        *SoloApi(config.auth, now=solo_clock).routes(),
        Route("/mad-xix/healthz", _healthz),
        Route("/mad-xix/teams", _teams),
        Route("/mad-xix/audio", _audio),
        Route("/mad-xix/join.svg", _join_qr(config.auth.public_url)),
        Route("/mad-xix/auth/login", login.login),
        Route("/mad-xix/auth/callback", login.callback),
        Route("/mad-xix/auth/logout", login.logout, methods=["POST"]),
        Route("/mad-xix/auth/me", login.me),
        # Before the general static mount; read at app build time so tests can patch AUDIO_DIR.
        Mount(
            "/mad-xix/static/audio",
            app=_NoCacheStatic(directory=AUDIO_DIR, check_dir=False),
            name="audio",
        ),
        Mount("/mad-xix/static", app=_NoCacheStatic(directory=STATIC_DIR), name="static"),
        WebSocketRoute("/ws", _ws),
        Route("/mcp", mcp_app, methods=["GET", "POST", "DELETE", "OPTIONS"]),
        Route("/.well-known/oauth-protected-resource", prm),
        Route("/.well-known/oauth-protected-resource/mcp", prm),
        Route("/.well-known/oauth-authorization-server", well_known.authorization_server),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
    return app


def app_from_env() -> Starlette:
    """Factory for ``uvicorn --factory mad_xix.server:app_from_env``."""
    return create_app(config_from_env())


# ---- HTTP ------------------------------------------------------------------------------------


# Static files carry no freshness info of their own (the deploy bundle zeroes mtimes to 1980), so
# Safari would cache them heuristically for years and pair a new page with an old script. Two
# guards: every static response is ``no-cache`` (always revalidated by ETag), and page shells
# stamp each script/stylesheet URL with a content hash, so a device holding a stale copy from
# before this fix fetches the new file anyway.
_ASSET_REF = re.compile(r'"/mad-xix/static/([\w./-]+\.(?:js|css))"')


class _NoCacheStatic(StaticFiles):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_no_cache(message: dict[str, object]) -> None:
            if message["type"] == "http.response.start":
                headers = [
                    (k, v)
                    for k, v in message.get("headers", [])  # type: ignore[attr-defined]
                    if k.lower() != b"cache-control"
                ]
                message = {**message, "headers": [*headers, (b"cache-control", b"no-cache")]}
            await send(message)

        await super().__call__(scope, receive, send_no_cache)  # type: ignore[arg-type]


def _asset_version(rel: str) -> str | None:
    path = (STATIC_DIR / rel).resolve()
    if STATIC_DIR.resolve() not in path.parents or not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def versioned_page(html: str) -> str:
    """Add ``?v=<content hash>`` to each static script/stylesheet URL (missing files untouched)."""

    def stamp(m: re.Match[str]) -> str:
        v = _asset_version(m.group(1))
        return m.group(0) if v is None else f'"/mad-xix/static/{m.group(1)}?v={v}"'

    return _ASSET_REF.sub(stamp, html)


# The chooser's "Solo" tile: only rendered for an allowlisted host session (solo play is
# Steve-only for now, so guests never see a link that would just say "Not authorized").
SOLO_LINK_MARKER = "<!--solo-link-->"
BUILD_MARKER = "<!--build-->"
SOLO_LINK = (
    '<a href="/mad-xix/solo" class="tile rounded-2xl px-4 py-5 text-center font-display '
    'text-xl uppercase active:scale-[0.98]">Solo</a>'
)


def _page(
    name: str, *, themed: bool = True, auth: AuthConfig | None = None
) -> Callable[[Request], Response]:
    path = PAGES_DIR / name

    def endpoint(request: Request) -> Response:
        # Hashed per request: a handful of small files, and dev edits show up without a restart.
        html = versioned_page(path.read_text(encoding="utf-8"))
        if SOLO_LINK_MARKER in html:
            session = None if auth is None else read_session(auth, request.cookies)
            host = session is not None and auth is not None and auth.allowed(session.user_id)
            html = html.replace(SOLO_LINK_MARKER, SOLO_LINK if host else "", 1)
        # The active game's color overrides (validated #rrggbb only) so the first paint is themed;
        # client.js keeps this element in step with every state afterwards.
        css = theme_css(expand_theme(request.app.state.active.engine.game.theme)) if themed else ""
        metas = (
            f'<meta name="madxix-client" content="{CLIENT}">'
            f'<meta name="madxix-build" content="{escape(BUILD, quote=True)}">'
        )
        html = html.replace("</head>", f'<style id="theme">{css}</style>{metas}</head>', 1)
        html = html.replace(BUILD_MARKER, escape(BUILD), 1)
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    return endpoint


def audio_manifest() -> dict[str, str]:
    """Cue name -> content-hashed URL, for each cue that has a sound file (others are omitted)."""
    cues: dict[str, str] = {}
    for cue in AUDIO_CUES:
        for ext in AUDIO_EXTS:
            path = AUDIO_DIR / f"{cue}{ext}"
            if path.is_file():
                v = hashlib.sha256(path.read_bytes()).hexdigest()[:10]
                cues[cue] = f"/mad-xix/static/audio/{cue}{ext}?v={v}"
                break
    return cues


def _audio(_request: Request) -> Response:
    """Which cues have custom sound files (computed per request, so a new file needs no restart)."""
    return JSONResponse({"cues": audio_manifest()}, headers={"Cache-Control": "no-cache"})


PLAY_PATH = "/mad-xix/play"


def join_qr_svg(public_url: str) -> bytes:
    """QR code (SVG) for ``<public_url>/mad-xix/play``: black modules on white with the full
    4-module quiet zone, sized by its viewBox only (the board scales it)."""
    qr = segno.make(public_url.rstrip("/") + PLAY_PATH, error="m", micro=False)
    buf = io.BytesIO()
    qr.save(
        buf,
        kind="svg",
        border=4,
        dark="#000",
        light="#fff",
        xmldecl=False,
        omitsize=True,
        title="Scan to join MAD XIX",
    )
    return buf.getvalue()


def _join_qr(public_url: str) -> Callable[[Request], Response]:
    svg = join_qr_svg(public_url)  # the URL is fixed per process: render once

    def endpoint(_request: Request) -> Response:
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})

    return endpoint


def _healthz(request: Request) -> Response:
    active: ActiveGame = request.app.state.active
    hub: Hub = request.app.state.hub
    return JSONResponse(
        {"ok": True, "game_id": active.game_id, "seq": active.engine.state.seq}
        | {"connections": len(hub.connections), "build": BUILD, "client": CLIENT}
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
    auth: AuthConfig = websocket.app.state.auth
    host_user = host_user_from_cookies(auth, websocket.headers, websocket.cookies)
    await websocket.accept()
    conn = hub.connect(host_user)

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
