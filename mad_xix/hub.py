"""WebSocket connection hub: roles, host authorization, per-role state broadcast.

Protocol (JSON text frames; see CLAUDE.md "Game server" for the summary the views build on).

Client -> server
    {"type": "hello", "role": "board"}
    {"type": "hello", "role": "host"}
    {"type": "hello", "role": "player", "team": "left", "device": "<stable id>", "name": "Bob"}
    {"type": "leave"}                               -- back to un-greeted (phone re-picking team)
    {"type": "ping"}
    {"type": <engine command>, ...args, "id": <optional, echoed on errors/results>}
    {"type": "set_team_names", "names": {"left"?: str, "center"?: str, "right"?: str}}
        -- host only, handled here (not the engine): saves the active game's team names (only the
           keys passed; trimmed; blank = default name; max 24 chars) via the store, then
           ``ActiveGame.reload_content`` (live state untouched; everyone gets the new names)
    {"type": "set_active_game", "game_id": <int>}
        -- host only, handled here: switch the active game (clue set) via ``ActiveGame.switch``
           (the outgoing game's live state stays saved, so switching back resumes it; timer
           settings carry over). Everyone gets the new game's state; an unknown id is an
           ``error`` "no such game"
    {"type": "show_join_qr", "show": bool}
        -- host only, handled here: show/hide the full-screen "join the game" QR on the board
           (``/mad-xix/join.svg`` -> ``<public url>/mad-xix/play``). Hub memory only: not engine
           state, never persisted, untouched by undo/reset/game switches. Allowed only between
           clues (``JOIN_QR_PHASES``: ``board``, ``final_standings``, ``tiebreak_done``); showing
           it elsewhere is an ``error``, and any transition into another phase (a clue picked, a
           Daily Double, Final, the tiebreaker) clears it, so it never covers live play. A
           category reveal also clears it, and showing it clears the tutorial
    {"type": "show_tutorial", "show": bool}
        -- host only, handled here: show/hide the pregame tutorial slideshow on the board. Same
           hub-memory-only rules as the QR, but only before the game starts (``JOIN_QR_PHASES``
           and not ``engine.started``, else ``error`` "the tutorial plays before the game
           starts"); exclusive with the QR; cleared by a category reveal, a pick or any other
           phase change. States carry ``tutorial``: null | {"early_lockout": <seconds>}

Final (players): each team has ONE shared wager and ONE shared response; phones send them live as
teammates type (debounced, and on blur), last write wins, and every phone on the team sees the saved
value in its state (``final.teams[<team>]``).
    {"type": "final_wager", "amount": <int $0..max(0, score)> | null}   -- null clears it
    {"type": "final_response", "response": "<text>"}  -- saved as typed (≤ MAX_FINAL_RESPONSE_LEN);
                                                     blank clears; stripped when the clock ends
Whatever is saved when the Final clock runs out is the team's response; a missing wager is $0 at
``lock_wagers``.

``hello`` must come first and may be re-sent (e.g. a phone switching team or name; a connection's
device id is fixed by its first player hello). Teams lock once the game has started
(``GameEngine.started``: a clue picked, i.e. a played cell, a clue up, or past Single) and stay
locked until ``reset_game``: a player hello naming a different team from the one that connection
or device id last joined gets ``error`` "teams are locked once the game starts" (the hub keeps
each device's last team in memory only; a restart forgets it). In ``final_wagers``,
``final_locked``, ``final_answering`` and the live tiebreaker (``tiebreak_category`` through
``tiebreak_answering``) the same refusal says "teams are locked during Final". Rejoining the same
team (a reconnect or a rename), or a device id the hub hasn't seen joining any team (a late
arrival), is always fine. The public projection's ``teams_locked`` tells phones to hide their
"change name / team" link. A player ``name`` is
required: it is trimmed and runs of spaces collapsed, then must be 1-20 ASCII letters/digits with
single spaces between words (``content.normalize_player_name``); anything else is an ``error``.

Host authorization is decided once, on the WebSocket upgrade, from the Clerk session cookie
(``mad_xix.auth``): the server passes the allowlisted user to ``Hub.connect(host_user=...)``. A
host hello on a connection without one gets the public view and its ``HOST_COMMANDS`` are
rejected (sign in at ``/mad-xix/auth/login``, then reconnect). Players may send
``PLAYER_COMMANDS`` and their ``team``/``device``/``name`` always come from their ``hello`` (any in
the message are ignored; a winning buzz records the name as ``current.buzzed_player``, or
``tiebreak.buzzed_player`` in the tiebreaker); the board sends nothing but ``hello``/``ping``.

Tiebreaker: the same ``buzz`` message. Only the tied teams (``tiebreak.tied``) can buzz; any other
team's buzz gets ``buzz_result`` ``team_locked``. Host commands: ``play_tiebreaker`` (from
``final_standings``; the host projection's ``tiebreaker.can_play`` says whether it's allowed),
``show_tiebreaker_clue``, then the usual ``open_buzzers`` / ``judge`` / ``kill_clue`` /
``cancel_clue`` / ``undo``, and ``show_standings`` to go back from ``tiebreak_done``.

Server -> client
    {"type": "welcome", "role": ..., "team": ..., "authed": bool,
     "client": "<12 hex>", "build": "<label>"}
    (client = fingerprint of the pages/static the server serves: pages offer a refresh when it
    differs from the one they loaded; build = the human build label)
    {"type": "state", "state": <projection>}       -- on hello and after every transition (and
                                                       on a ``show_join_qr`` toggle); stamped at
                                                       send time with ``server_time``, the timer's
                                                       and ``hold``'s ``remaining`` and ``join_qr``
                                                       (bool; phones ignore it). ``hold`` = courtesy
                                                       hold {team, duration, deadline, remaining}
                                                       or null
    {"type": "devices", "teams": {"left": n, ...}, "names": {"left": ["Bob", ...], ...},
     "boards": n, "hosts": n}                       -- authed hosts; names sorted, distinct
    {"type": "games", "games": [{"id": n, "name": "...", "active": bool}, ...]}
                                                    -- authed hosts: on hello and whenever the
                                                       list or the active game changes (seen at
                                                       the next state broadcast, so MCP
                                                       ``set_active_game`` is covered too)
    {"type": "buzz_result", "result": "won"|"early"|"held"|..., "locked_until": ts|null, "id"?}
        (result: won, early, locked_out, team_locked, too_late = another team has it,
         already_in = your own team has it, ignored)
    {"type": "error", "message": "...", "id"?}       -- only to the sender
    {"type": "pong"}

Projections: board and unauthorized hosts get ``projection("public")``; players get
``projection("public", team=<their team>)`` (their own Final wager/response); authed hosts get
``projection("host")`` (responses, notes). State sends are coalesced per connection: a slow
socket only ever receives the newest state.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from .content import (
    PLAYER_NAME_RULE,
    TEAMS,
    ContentError,
    TeamId,
    is_team,
    normalize_player_name,
    normalize_team_names,
)
from .engine import (
    FINAL_TEAM_LOCK_PHASES,
    HOST_COMMANDS,
    PLAYER_COMMANDS,
    BuzzResult,
    GameEngine,
    GameError,
    Phase,
)
from .version import BUILD, CLIENT

log = logging.getLogger("mad_xix.hub")

Role = Literal["board", "host", "player"]
ROLES: tuple[Role, ...] = ("board", "host", "player")

MAX_MESSAGE_CHARS = 8_192
MAX_DEVICE_ID_CHARS = 64
MAX_OUTBOX = 256

TEAM_LOCK_PHASES = FINAL_TEAM_LOCK_PHASES  # Final/tiebreaker lock: its own message
TEAMS_LOCKED = "teams are locked during Final"
TEAMS_LOCKED_STARTED = "teams are locked once the game starts"
# Host commands the hub handles itself (content edits, not engine transitions).
HUB_HOST_COMMANDS = frozenset(
    {"set_team_names", "set_active_game", "show_join_qr", "show_tutorial"}
)
# Phases where the join QR may cover the board (between clues); entering any other clears it.
JOIN_QR_PHASES = frozenset({Phase.BOARD, Phase.FINAL_STANDINGS, Phase.TIEBREAK_DONE})

ViewKey = tuple[str, TeamId | None]  # ("host", None) | ("public", None) | ("public", team)

Send = Callable[[str], Any]  # async callable: send one text frame


@dataclass(eq=False)
class Connection:
    """One WebSocket. The hub owns its outbox; the server's writer task drains it."""

    role: Role | None = None
    team: TeamId | None = None
    device: str | None = None  # fixed by the first player hello; never changes afterwards
    name: str | None = None  # player's validated name (from the latest player hello)
    host_user: str | None = None  # allowlisted Clerk user id from the upgrade's session cookie
    authed: bool = False  # role == "host" and host_user is set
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
        set_team_names: Callable[[Mapping[str, Any]], object] | None = None,
        switch_game: Callable[[int], object] | None = None,
        list_games: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        self._engine = engine_getter
        # Hub-level host command ``set_team_names``: saves content (not engine state), so the
        # server wires it to the store + ``ActiveGame.reload_content`` (which broadcasts).
        self._set_team_names = set_team_names
        # Hub-level host command ``set_active_game``: the server wires it to
        # ``ActiveGame.switch`` (``engine.load_game`` commits, so subscribers broadcast). It may
        # raise ``LookupError`` (``StoreError``) for an unknown id.
        self._switch_game = switch_game
        # ``[{id, name, active}]`` for the host's game picker (``games`` message).
        self._list_games = list_games
        self._games_sent: str | None = None  # last ``games`` frame sent to hosts
        self.connections: set[Connection] = set()
        self._views: dict[ViewKey, dict[str, Any]] = {}
        self._views_seq: int | None = None
        # Last team each player device id joined (in memory; for the Final team lock).
        self._device_team: dict[str, TeamId] = {}
        # Full-screen join QR on the board (``show_join_qr``); hub memory only.
        self.join_qr = False
        # Pregame tutorial slideshow on the board (``show_tutorial``); hub memory only.
        self.tutorial = False
        self._revealed_seen: int | None = None  # last ``categories_revealed`` seen

    # ---- engine side -----------------------------------------------------------------------

    def attach(self, engine: GameEngine) -> Callable[[], None]:
        """Subscribe to transitions; returns the unsubscribe function."""
        return engine.subscribe(lambda _e: self.broadcast_state())

    def broadcast_state(self) -> None:
        """Invalidate cached projections and queue a state send to every greeted connection."""
        engine = self._engine()
        if self.join_qr and engine.state.phase not in JOIN_QR_PHASES:
            self.join_qr = False  # play started: never cover a live clue
        if self.tutorial and (engine.state.phase not in JOIN_QR_PHASES or engine.started):
            self.tutorial = False
        revealed = engine.state.categories_revealed
        if self._revealed_seen is not None and revealed > self._revealed_seen:
            self.join_qr = False  # a category reveal means the show is on
            self.tutorial = False
        self._revealed_seen = revealed
        self._views.clear()
        for conn in self.connections:
            if conn.role is not None:
                self._queue_state(conn)
        self._refresh_games()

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
        fresh = {
            **proj,
            "server_time": now,
            "join_qr": self.join_qr,
            "tutorial": self._tutorial_stamp(engine),
        }
        timer = proj.get("timer")
        if timer is not None:
            fresh["timer"] = {**timer, "remaining": max(0.0, timer["deadline"] - now)}
        hold = proj.get("hold")
        if hold is not None:
            fresh["hold"] = {**hold, "remaining": max(0.0, hold["deadline"] - now)}
        return json.dumps({"type": "state", "state": fresh})

    def _tutorial_stamp(self, engine: GameEngine) -> dict[str, Any] | None:
        if not self.tutorial:
            return None
        return {"early_lockout": float(engine.state.settings["early_lockout"])}

    # ---- connection lifecycle --------------------------------------------------------------

    def connect(self, host_user: str | None = None) -> Connection:
        """Register a socket. ``host_user``: the allowlisted Clerk user behind it, if any."""
        conn = Connection(host_user=host_user)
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
        if kind in HOST_COMMANDS or kind in HUB_HOST_COMMANDS:
            if conn.role != "host":
                raise GameError("that's a host action")
            if not conn.authed:
                raise GameError("sign in as the host first")
            if kind == "set_team_names":
                self._team_names(msg)
            elif kind == "set_active_game":
                self._active_game(msg)
            elif kind == "show_join_qr":
                self._show_join_qr(msg)
            elif kind == "show_tutorial":
                self._show_tutorial(msg)
            else:
                self._engine().apply(msg)
            return
        if kind in PLAYER_COMMANDS:
            if conn.role != "player" or conn.team is None or conn.device is None:
                raise GameError("only player phones can do that")
            cmd = {**msg, "team": conn.team, "device": conn.device, "player": conn.name}
            result = self._engine().apply(cmd)
            if isinstance(result, BuzzResult):
                self._buzz_result(conn, result, ref)
            return
        raise GameError(f"unknown message type {kind[:40]!r}")

    def _team_names(self, msg: Mapping[str, Any]) -> None:
        if self._set_team_names is None:
            raise GameError("renaming teams isn't available here")
        names = msg.get("names")
        try:
            normalize_team_names(names)  # validate up front: bad input never reaches the store
        except ContentError as e:
            raise GameError(str(e)) from e
        assert isinstance(names, Mapping)
        self._set_team_names(names)

    def _active_game(self, msg: Mapping[str, Any]) -> None:
        if self._switch_game is None:
            raise GameError("switching games isn't available here")
        game_id = msg.get("game_id")
        if not isinstance(game_id, int) or isinstance(game_id, bool):
            raise GameError("game_id must be a whole number")
        try:
            self._switch_game(game_id)
        except LookupError as e:
            raise GameError("no such game") from e
        self._refresh_games()  # also covers a switch to the already-active game (no transition)

    def _show_join_qr(self, msg: Mapping[str, Any]) -> None:
        show = msg.get("show")
        if not isinstance(show, bool):
            raise GameError("show must be true or false")
        if show and self._engine().state.phase not in JOIN_QR_PHASES:
            raise GameError("the join QR can only go up between clues")
        if show:
            self._revealed_seen = self._engine().state.categories_revealed
        if show != self.join_qr or (show and self.tutorial):
            self.join_qr = show
            if show:
                self.tutorial = False
            self._resend_state()

    def _show_tutorial(self, msg: Mapping[str, Any]) -> None:
        show = msg.get("show")
        if not isinstance(show, bool):
            raise GameError("show must be true or false")
        engine = self._engine()
        if show and (engine.state.phase not in JOIN_QR_PHASES or engine.started):
            raise GameError("the tutorial plays before the game starts")
        if show:
            self._revealed_seen = engine.state.categories_revealed
        if show != self.tutorial or (show and self.join_qr):
            self.tutorial = show
            if show:
                self.join_qr = False
            self._resend_state()

    def _resend_state(self) -> None:
        for conn in self.connections:  # views are unchanged: just re-send with the new stamps
            if conn.role is not None:
                self._queue_state(conn)

    def _hello(self, conn: Connection, msg: Mapping[str, Any]) -> None:
        role = msg.get("role")
        if role not in ROLES:
            raise GameError("role must be board, host or player")
        team: TeamId | None = None
        device: str | None = None
        name: str | None = None
        if role == "player":
            raw_team, raw_device = msg.get("team"), msg.get("device")
            if not is_team(raw_team):
                raise GameError(f"team must be one of {', '.join(TEAMS)}")
            if not isinstance(raw_device, str) or not 0 < len(raw_device) <= MAX_DEVICE_ID_CHARS:
                raise GameError("player needs a device id")
            if conn.device is not None and raw_device != conn.device:
                # Keeps early-buzz lockouts and device counts honest on this socket.
                raise GameError("device id can't change on this connection")
            name = normalize_player_name(msg.get("name"))
            if name is None:
                raise GameError(PLAYER_NAME_RULE)
            team, device = cast(TeamId, raw_team), raw_device
            # Team lock (game started, or Final/tiebreaker): compare with this connection's /
            # device's last team. Same team (e.g. a rename) and unseen devices are fine.
            prev = (conn.team if conn.role == "player" else None) or self._device_team.get(device)
            engine = self._engine()
            if engine.teams_locked and prev not in (None, team):
                if engine.state.phase in TEAM_LOCK_PHASES:
                    raise GameError(TEAMS_LOCKED)
                raise GameError(TEAMS_LOCKED_STARTED)
            self._device_team[device] = team
        conn.role, conn.team, conn.name = role, team, name
        conn.authed = role == "host" and conn.host_user is not None
        conn.device = conn.device or device
        self._welcome(conn)
        self._queue_state(conn)
        self._broadcast_devices()
        if conn.authed:
            self._refresh_games(conn)

    def _leave(self, conn: Connection) -> None:
        """Back to un-greeted (e.g. a phone choosing a new team): no state, not counted."""
        conn.role, conn.team, conn.name, conn.authed = None, None, None, False
        self._welcome(conn)
        self._broadcast_devices()

    # ---- outbound --------------------------------------------------------------------------

    def _welcome(self, conn: Connection) -> None:
        self._send(
            conn,
            {
                "type": "welcome",
                "role": conn.role,
                "team": conn.team,
                "authed": conn.authed,
                "client": CLIENT,
                "build": BUILD,
            },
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
        names: dict[str, set[str]] = {t: set() for t in TEAMS}
        boards = hosts = 0
        for c in self.connections:
            if c.role == "player" and c.team is not None and c.device is not None:
                teams[c.team].add(c.device)
                if c.name:
                    names[c.team].add(c.name)
            elif c.role == "board":
                boards += 1
            elif c.role == "host":
                hosts += 1
        return {
            "teams": {t: len(d) for t, d in teams.items()},
            "names": {t: sorted(n, key=str.lower) for t, n in names.items()},
            "boards": boards,
            "hosts": hosts,
        }

    def _devices_msg(self) -> dict[str, Any]:
        return {"type": "devices", **self.device_counts()}

    def _broadcast_devices(self) -> None:
        msg = json.dumps(self._devices_msg())
        for c in self.connections:
            if c.role == "host" and c.authed:
                c.outbox.put_nowait(msg)

    def _refresh_games(self, greeted: Connection | None = None) -> None:
        """Send the ``games`` list to every authed host when it changed since the last send, else
        only to ``greeted`` (a host that just said hello). No authed host -> no query."""
        if self._list_games is None:
            return
        hosts = [c for c in self.connections if c.role == "host" and c.authed]
        if not hosts:
            self._games_sent = None  # the next host hello sends a fresh list anyway
            return
        frame = json.dumps({"type": "games", "games": self._list_games()})
        if frame != self._games_sent:
            self._games_sent = frame
            targets = hosts
        else:
            targets = [greeted] if greeted is not None else []
        for c in targets:
            c.outbox.put_nowait(frame)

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
