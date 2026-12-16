"""WebSocket connection hub: roles, host PIN, per-role state broadcast.

Protocol (JSON text frames; see CLAUDE.md "Game server" for the summary the views build on).

Client -> server
    {"type": "hello", "role": "board"}
    {"type": "hello", "role": "host", "pin": "1234"}
    {"type": "hello", "role": "player", "team": "left", "device": "<stable id>"}
    {"type": "auth", "pin": "1234"}                 -- host retry after a wrong PIN
    {"type": "leave"}                               -- back to un-greeted (phone re-picking team)
    {"type": "ping"}
    {"type": <engine command>, ...args, "id": <optional, echoed on errors/results>}

``hello`` must come first and may be re-sent (e.g. a phone switching team; a connection's device
id is fixed by its first player hello). Wrong PINs: 5 on one socket closes it; 10 across all
sockets within 60 s blocks every PIN attempt for 30 s (doubling, max 15 min). Hosts may send
``HOST_COMMANDS`` only once the PIN is verified on that connection; players may send
``PLAYER_COMMANDS`` and their ``team``/``device`` always come from their ``hello`` (any in the
message are ignored); the board sends nothing but ``hello``/``ping``.

Server -> client
    {"type": "welcome", "role": ..., "team": ..., "authed": bool}
    {"type": "state", "state": <projection>}       -- on hello and after every transition
    {"type": "devices", "teams": {"left": n, ...}, "boards": n, "hosts": n}   -- authed hosts
    {"type": "buzz_result", "result": "won"|"early"|..., "locked_until": ts|null, "id"?}
    {"type": "error", "message": "...", "id"?}       -- only to the sender
    {"type": "pong"}

Projections: board and unauthenticated hosts get ``projection("public")``; players get
``projection("public", team=<their team>)`` (their own Final wager/response); authed hosts get
``projection("host")`` (responses, notes). State sends are coalesced per connection: a slow
socket only ever receives the newest state.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .content import TEAMS, TeamId, is_team
from .engine import HOST_COMMANDS, PLAYER_COMMANDS, BuzzResult, GameEngine, GameError

log = logging.getLogger("mad_xix.hub")

Role = Literal["board", "host", "player"]
ROLES: tuple[Role, ...] = ("board", "host", "player")

MAX_MESSAGE_CHARS = 8_192
MAX_DEVICE_ID_CHARS = 64
MAX_OUTBOX = 256

# Host PIN brute-force limits (no IP-based limiting: everything arrives via CloudFront).
MAX_PIN_FAILURES_PER_CONNECTION = 5  # then the socket is closed
GLOBAL_PIN_FAILURES = 10  # wrong PINs within GLOBAL_PIN_WINDOW (all sockets) ...
GLOBAL_PIN_WINDOW = 60.0
PIN_COOLDOWN_START = 30.0  # ... reject every PIN attempt this long; doubles each time, capped
PIN_COOLDOWN_MAX = 15 * 60.0

ViewKey = tuple[str, TeamId | None]  # ("host", None) | ("public", None) | ("public", team)

Send = Callable[[str], Any]  # async callable: send one text frame


@dataclass(eq=False)
class Connection:
    """One WebSocket. The hub owns its outbox; the server's writer task drains it."""

    role: Role | None = None
    team: TeamId | None = None
    device: str | None = None  # fixed by the first player hello; never changes afterwards
    authed: bool = False
    pin_failures: int = 0
    outbox: asyncio.Queue[str | None] = field(default_factory=asyncio.Queue)
    state_pending: bool = False

    @property
    def view_key(self) -> ViewKey:
        if self.role == "host" and self.authed:
            return ("host", None)
        if self.role == "player":
            return ("public", self.team)
        return ("public", None)


class Hub:
    def __init__(
        self,
        engine_getter: Callable[[], GameEngine],
        host_pin: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not host_pin:
            raise ValueError("host PIN must be non-empty")
        self._engine = engine_getter
        self._pin = host_pin
        self._clock = clock
        self.connections: set[Connection] = set()
        self._views: dict[ViewKey, dict[str, Any]] = {}
        self._views_seq: int | None = None
        self._pin_failures: list[float] = []  # recent wrong-PIN times (all connections)
        self._pin_blocked_until = 0.0
        self._pin_cooldown = PIN_COOLDOWN_START

    # ---- engine side -----------------------------------------------------------------------

    def attach(self, engine: GameEngine) -> Callable[[], None]:
        """Subscribe to transitions; returns the unsubscribe function."""
        return engine.subscribe(lambda _e: self.broadcast_state())

    def broadcast_state(self) -> None:
        """Invalidate cached projections and queue a state send to every greeted connection."""
        self._views.clear()
        for conn in self.connections:
            if conn.role is not None:
                self._queue_state(conn)

    def _view(self, key: ViewKey) -> str:
        """The state frame for ``key``: projection cached per ``seq``, clock fields fresh."""
        engine = self._engine()
        if self._views_seq != engine.state.seq:
            self._views.clear()
            self._views_seq = engine.state.seq
        proj = self._views.get(key)
        if proj is None:
            role, team = key
            proj = (
                engine.projection("host") if role == "host" else engine.projection("public", team)
            )
            self._views[key] = proj
        # Timers tick without bumping seq, so re-stamp the time-dependent fields on every send.
        now = engine.scheduler.now()
        fresh = {**proj, "server_time": now}
        timer = proj.get("timer")
        if timer is not None:
            fresh["timer"] = {**timer, "remaining": max(0.0, timer["deadline"] - now)}
        return json.dumps({"type": "state", "state": fresh})

    # ---- connection lifecycle --------------------------------------------------------------

    def connect(self) -> Connection:
        conn = Connection()
        self.connections.add(conn)
        return conn

    def disconnect(self, conn: Connection) -> None:
        if conn in self.connections:
            self.connections.discard(conn)
            conn.outbox.put_nowait(None)
            if conn.role is not None:
                self._broadcast_devices()

    async def drain(self, conn: Connection, send: Send) -> None:
        """Writer loop for one connection: send queued frames until disconnect."""
        while True:
            item = await conn.outbox.get()
            if item is None:
                return
            if item == _STATE:
                conn.state_pending = False
                item = self._view(conn.view_key)
            await send(item)

    # ---- inbound ---------------------------------------------------------------------------

    def handle_text(self, conn: Connection, text: str) -> None:
        """Process one inbound frame. Never raises: problems go back to this sender only."""
        if conn.outbox.qsize() > MAX_OUTBOX:
            return  # client isn't reading its replies; drop input rather than buffer forever
        if len(text) > MAX_MESSAGE_CHARS:
            self._error(conn, "message too large")
            return
        try:
            msg = json.loads(text)
        except (ValueError, RecursionError):
            self._error(conn, "malformed JSON")
            return
        if not isinstance(msg, dict):
            self._error(conn, "expected a JSON object")
            return
        ref = msg.get("id")
        if ref is not None and not isinstance(ref, str | int):
            ref = None
        try:
            self._dispatch(conn, msg, ref)
        except GameError as e:
            self._error(conn, str(e), ref)
        except Exception:
            log.exception("unhandled error processing %r", msg.get("type"))
            self._error(conn, "server error", ref)

    def _dispatch(self, conn: Connection, msg: Mapping[str, Any], ref: str | int | None) -> None:
        kind = msg.get("type")
        if not isinstance(kind, str):
            raise GameError("message needs a string 'type'")
        if kind == "ping":
            self._send(conn, {"type": "pong"})
            return
        if kind == "hello":
            self._hello(conn, msg)
            return
        if conn.role is None:
            raise GameError("say hello first")
        if kind == "leave":
            self._leave(conn)
            return
        if kind == "auth":
            if conn.role != "host":
                raise GameError("only the host page authenticates")
            self._auth(conn, msg.get("pin"))
            return
        if kind in HOST_COMMANDS:
            if conn.role != "host":
                raise GameError("that's a host action")
            if not conn.authed:
                raise GameError("enter the host PIN first")
            self._engine().apply(msg)
            return
        if kind in PLAYER_COMMANDS:
            if conn.role != "player" or conn.team is None or conn.device is None:
                raise GameError("only player phones can do that")
            cmd = {**msg, "team": conn.team, "device": conn.device}
            result = self._engine().apply(cmd)
            if isinstance(result, BuzzResult):
                self._buzz_result(conn, result, ref)
            return
        raise GameError(f"unknown message type {kind[:40]!r}")

    def _hello(self, conn: Connection, msg: Mapping[str, Any]) -> None:
        role = msg.get("role")
        if role not in ROLES:
            raise GameError("role must be board, host or player")
        team: TeamId | None = None
        device: str | None = None
        if role == "player":
            raw_team, raw_device = msg.get("team"), msg.get("device")
            if not is_team(raw_team):
                raise GameError(f"team must be one of {', '.join(TEAMS)}")
            if not isinstance(raw_device, str) or not 0 < len(raw_device) <= MAX_DEVICE_ID_CHARS:
                raise GameError("player needs a device id")
            if conn.device is not None and raw_device != conn.device:
                # Keeps early-buzz lockouts and device counts honest on this socket.
                raise GameError("device id can't change on this connection")
            team, device = raw_team, raw_device
        conn.role, conn.team, conn.authed = role, team, False
        conn.device = conn.device or device
        pin = msg.get("pin")
        pin_error: str | None = None
        if role == "host" and pin is not None:
            pin_error = self._check_pin(conn, pin)
            conn.authed = pin_error is None
        self._welcome(conn)
        if pin_error is not None:
            self._error(conn, pin_error)
            if conn.pin_failures >= MAX_PIN_FAILURES_PER_CONNECTION:
                self.disconnect(conn)  # the server closes the socket once the outbox drains
                return
        self._queue_state(conn)
        self._broadcast_devices()

    def _leave(self, conn: Connection) -> None:
        """Back to un-greeted (e.g. a phone choosing a new team): no state, not counted."""
        conn.role, conn.team, conn.authed = None, None, False
        self._welcome(conn)
        self._broadcast_devices()

    def _auth(self, conn: Connection, pin: object) -> None:
        error = self._check_pin(conn, pin)
        if error is not None:
            conn.authed = False
            self._welcome(conn)
            self._error(conn, error)
            if conn.pin_failures >= MAX_PIN_FAILURES_PER_CONNECTION:
                self.disconnect(conn)
            return
        conn.authed = True
        self._welcome(conn)
        self._queue_state(conn)
        self._send(conn, self._devices_msg())

    def _check_pin(self, conn: Connection, pin: object) -> str | None:
        """``None`` if the PIN is right; else a user-safe error (and the failure is counted)."""
        now = self._clock()
        if now < self._pin_blocked_until:
            wait = int(self._pin_blocked_until - now) + 1
            return f"too many wrong PINs; try again in {wait} s"
        ok = (
            isinstance(pin, str | int)
            and not isinstance(pin, bool)
            and hmac.compare_digest(str(pin).encode(), self._pin.encode())
        )
        if ok:
            return None
        conn.pin_failures += 1
        self._pin_failures = [t for t in self._pin_failures if t > now - GLOBAL_PIN_WINDOW]
        self._pin_failures.append(now)
        if len(self._pin_failures) >= GLOBAL_PIN_FAILURES:
            log.warning(
                "host PIN: %d wrong in %.0f s; blocking", GLOBAL_PIN_FAILURES, GLOBAL_PIN_WINDOW
            )
            self._pin_blocked_until = now + self._pin_cooldown
            self._pin_cooldown = min(self._pin_cooldown * 2, PIN_COOLDOWN_MAX)
            self._pin_failures.clear()
        return "wrong host PIN"

    # ---- outbound --------------------------------------------------------------------------

    def _welcome(self, conn: Connection) -> None:
        self._send(
            conn, {"type": "welcome", "role": conn.role, "team": conn.team, "authed": conn.authed}
        )

    def _buzz_result(self, conn: Connection, result: BuzzResult, ref: str | int | None) -> None:
        assert conn.device is not None
        until = self._engine().device_locked_until(conn.device)
        msg: dict[str, Any] = {
            "type": "buzz_result",
            "result": str(result),
            "locked_until": until if result in (BuzzResult.EARLY, BuzzResult.LOCKED_OUT) else None,
        }
        if ref is not None:
            msg["id"] = ref
        self._send(conn, msg)

    def device_counts(self) -> dict[str, Any]:
        teams: dict[str, set[str]] = {t: set() for t in TEAMS}
        boards = hosts = 0
        for c in self.connections:
            if c.role == "player" and c.team is not None and c.device is not None:
                teams[c.team].add(c.device)
            elif c.role == "board":
                boards += 1
            elif c.role == "host":
                hosts += 1
        return {"teams": {t: len(d) for t, d in teams.items()}, "boards": boards, "hosts": hosts}

    def _devices_msg(self) -> dict[str, Any]:
        return {"type": "devices", **self.device_counts()}

    def _broadcast_devices(self) -> None:
        msg = json.dumps(self._devices_msg())
        for c in self.connections:
            if c.role == "host" and c.authed:
                c.outbox.put_nowait(msg)

    def _error(self, conn: Connection, message: str, ref: str | int | None = None) -> None:
        msg: dict[str, Any] = {"type": "error", "message": message}
        if ref is not None:
            msg["id"] = ref
        self._send(conn, msg)

    def _send(self, conn: Connection, msg: Mapping[str, Any]) -> None:
        conn.outbox.put_nowait(json.dumps(msg))

    def _queue_state(self, conn: Connection) -> None:
        if not conn.state_pending:
            conn.state_pending = True
            conn.outbox.put_nowait(_STATE)


_STATE = "\x00state"  # outbox marker: render this connection's current projection at send time
