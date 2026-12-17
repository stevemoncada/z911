"""Game server over real sockets: uvicorn on an ephemeral port, ``websockets`` clients."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from websockets.asyncio.client import ClientConnection, connect

from mad_xix.server import Config, create_app
from mad_xix.store import GameStore
from tests.helpers import make_game

PIN = "4242"
Msg = dict[str, Any]


def run(coro_fn: Callable[[Path], Coroutine[Any, Any, None]], tmp_path: Path) -> None:
    asyncio.run(asyncio.wait_for(coro_fn(tmp_path), timeout=20))


@asynccontextmanager
async def game_server(tmp_path: Path) -> AsyncIterator[str]:
    """Seed a game, run the real app in this loop, yield ``host:port``."""
    db = tmp_path / "game.db"
    store = GameStore(db)
    store.set_active_game(store.create_game("Test", make_game()))
    store.close()

    config = uvicorn.Config(
        create_app(Config(host_pin=PIN, db_path=str(db))),
        host="127.0.0.1",
        port=0,
        log_level="warning",
        ws_max_size=64 * 1024,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        if task.done():
            task.result()
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


class Client:
    def __init__(self, ws: ClientConnection) -> None:
        self.ws = ws
        self.seen: list[Msg] = []

    async def send(self, msg: Msg | str) -> None:
        await self.ws.send(msg if isinstance(msg, str) else json.dumps(msg))

    async def expect(self, pred: Callable[[Msg], bool], timeout: float = 3.0) -> Msg:
        async def loop() -> Msg:
            while True:
                raw = await self.ws.recv()
                assert isinstance(raw, str)
                msg: Msg = json.loads(raw)
                self.seen.append(msg)
                if pred(msg):
                    return msg

        return await asyncio.wait_for(loop(), timeout)

    async def state(self, pred: Callable[[Msg], bool] = lambda s: True) -> Msg:
        msg = await self.expect(lambda m: m["type"] == "state" and pred(m["state"]))
        return dict(msg["state"])

    async def error(self) -> str:
        return str((await self.expect(lambda m: m["type"] == "error"))["message"])

    async def alive(self) -> None:
        await self.send({"type": "ping"})
        await self.expect(lambda m: m["type"] == "pong")


@asynccontextmanager
async def client(addr: str, hello: Msg | None = None) -> AsyncIterator[Client]:
    async with connect(f"ws://{addr}/ws") as ws:
        c = Client(ws)
        if hello is not None:
            await c.send({"type": "hello", **hello})
            await c.expect(lambda m: m["type"] == "welcome")
        yield c


def phase(p: str) -> Callable[[Msg], bool]:
    return lambda s: s["phase"] == p


# ---- the integration test --------------------------------------------------------------------


async def _clue_open_buzz_judge(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "host", "pin": PIN}) as host,
        client(addr, {"role": "player", "team": "left", "device": "L1"}) as left,
        client(addr, {"role": "player", "team": "center", "device": "C1"}) as center,
    ):
        for c in (board, host, left, center):
            await c.state(phase("board"))

        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})

        host_view = await host.state(phase("reading"))
        assert host_view["current"]["response"] == "SECRET-RESPONSE single 0/0"
        board_view = await board.state(phase("reading"))
        assert board_view["current"]["clue"] == "single clue 0/0"
        assert "SECRET" not in json.dumps(board_view)
        assert "SECRET" not in json.dumps(await left.state(phase("reading")))

        # Early buzz: locked out briefly, answered to that phone only.
        await center.send({"type": "buzz", "id": 1})
        early = await center.expect(lambda m: m["type"] == "buzz_result")
        assert early["result"] == "early" and early["id"] == 1 and early["locked_until"]

        await host.send({"type": "open_buzzers"})
        await left.state(phase("open"))
        await left.send({"type": "buzz", "team": "right", "device": "spoofed"})
        won = await left.expect(lambda m: m["type"] == "buzz_result")
        assert won["result"] == "won"
        answering = await board.state(phase("answering"))
        assert answering["current"]["buzzed_team"] == "left"  # team comes from hello, not msg

        await center.send({"type": "buzz"})
        late = await center.expect(lambda m: m["type"] == "buzz_result")
        assert late["result"] in ("too_late", "locked_out")

        await host.send({"type": "judge", "correct": True})
        revealed = await board.state(phase("revealed"))
        assert revealed["current"]["response"] == "SECRET-RESPONSE single 0/0"  # now revealed
        assert {t["id"]: t["score"] for t in revealed["teams"]}["left"] == 200
        assert revealed["control"] == "left"
        assert not [m for m in board.seen if m["type"] in ("error", "buzz_result")]


def test_clue_open_buzz_judge_over_websockets(tmp_path: Path) -> None:
    run(_clue_open_buzz_judge, tmp_path)


# ---- host PIN --------------------------------------------------------------------------------


async def _host_pin(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, client(addr) as host:
        await host.send({"type": "hello", "role": "host", "pin": "0000"})
        welcome = await host.expect(lambda m: m["type"] == "welcome")
        assert welcome["authed"] is False
        assert await host.error() == "wrong host PIN"
        public = await host.state()
        assert public["role"] == "public"

        await host.send({"type": "set_control", "team": "left"})
        assert await host.error() == "enter the host PIN first"
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        assert await host.error() == "enter the host PIN first"

        await host.send({"type": "auth", "pin": PIN})
        assert (await host.expect(lambda m: m["type"] == "welcome"))["authed"] is True
        assert (await host.state(lambda s: s["role"] == "host"))["can_undo"] is False
        await host.expect(lambda m: m["type"] == "devices")
        await host.send({"type": "set_control", "team": "center"})
        assert (await host.state(lambda s: s["control"] == "center"))["role"] == "host"

        # A fresh connection must verify again: the PIN is per connection.
        async with client(addr, {"role": "host"}) as other:
            await other.send({"type": "set_control", "team": "left"})
            assert await other.error() == "enter the host PIN first"


def test_host_actions_need_pin_on_that_connection(tmp_path: Path) -> None:
    run(_host_pin, tmp_path)


async def _role_enforcement(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "right", "device": "R1"}) as player,
        client(addr) as anon,
    ):
        await player.send({"type": "set_control", "team": "right"})
        assert await player.error() == "that's a host action"
        await board.send({"type": "buzz"})
        assert await board.error() == "only player phones can do that"
        await board.send({"type": "auth", "pin": PIN})
        assert await board.error() == "only the host page authenticates"
        await anon.send({"type": "buzz"})
        assert await anon.error() == "say hello first"
        await anon.send({"type": "hello", "role": "player", "team": "nobody", "device": "x"})
        assert "team must be" in await anon.error()
        await anon.send({"type": "hello", "role": "player", "team": "left"})
        assert await anon.error() == "player needs a device id"


def test_roles_are_enforced(tmp_path: Path) -> None:
    run(_role_enforcement, tmp_path)


# ---- projections -----------------------------------------------------------------------------


async def _final_privacy(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "host", "pin": PIN}) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "left", "device": "L1"}) as left,
        client(addr, {"role": "player", "team": "center", "device": "C1"}) as center,
    ):
        await host.send({"type": "adjust_score", "team": "left", "delta": 1000})
        await host.send({"type": "adjust_score", "team": "center", "delta": 500})
        await host.send({"type": "end_round"})
        await host.send({"type": "end_round"})
        await host.state(phase("final_wagers"))

        def left_wagered(s: Msg) -> bool:
            return bool(s["final"] and s["final"]["teams"]["left"]["wager_submitted"])

        await left.send({"type": "final_wager", "amount": 777})
        mine = await left.state(left_wagered)
        assert mine["my_team"] == "left"
        assert mine["final"]["teams"]["left"]["wager"] == 777

        theirs = await center.state(left_wagered)
        assert theirs["final"]["teams"]["left"]["wager"] is None
        tv = await board.state(left_wagered)
        assert tv["final"]["teams"]["left"]["wager"] is None
        assert "SECRET" not in json.dumps(tv) + json.dumps(theirs) + json.dumps(mine)
        h = await host.state(left_wagered)
        assert h["final"]["teams"]["left"]["wager"] == 777
        assert h["final"]["response"] == "SECRET-FINAL-RESPONSE"


def test_projections_hide_responses_and_other_teams_final(tmp_path: Path) -> None:
    run(_final_privacy, tmp_path)


# ---- robustness ------------------------------------------------------------------------------


async def _malformed(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "host", "pin": PIN}) as host,
        client(addr, {"role": "board"}) as bystander,
    ):
        await bystander.state()
        bad: list[tuple[str | bytes, str]] = [
            ("not json", "malformed JSON"),
            ("[1, 2]", "expected a JSON object"),
            ("null", "expected a JSON object"),
            ('{"type": 5}', "message needs a string 'type'"),
            ('{"no": "type"}', "message needs a string 'type'"),
            ('{"type": "launch_missiles"}', "unknown message type"),
            ('{"type": "pick_clue"}', "bad 'pick_clue' command"),
            ('{"type": "pick_clue", "cat": "x", "row": 0}', "bad 'pick_clue' command"),
            ('{"type": "pick_clue", "cat": 99, "row": 0}', ""),
            ('{"type": "judge", "correct": "yes"}', ""),
            ('{"type": "adjust_score", "team": "left", "delta": 1e999}', "bad 'adjust_score'"),
            ('{"type": "set_wager", "amount": NaN}', ""),
            ('{"type": "hello", "role": "admin"}', "role must be board, host or player"),
            ("[" * 5000 + "]" * 5000, ""),
            ('{"type": "' + "x" * 9000 + '"}', "message too large"),
            (b"\xff\xfe binary", "malformed JSON"),
        ]
        for frame, expected in bad:
            await host.ws.send(frame)
            message = await host.error()
            assert expected in message, (frame[:40], message)
            assert message != "server error", frame[:40]
        await host.alive()
        await bystander.alive()
        assert not [m for m in bystander.seen if m["type"] == "error"]

        # Still a working host after all that (the bad hello demoted nothing).
        await host.send({"type": "set_control", "team": "right"})
        await host.state(lambda s: s["control"] == "right")


def test_malformed_messages_never_break_the_server(tmp_path: Path) -> None:
    run(_malformed, tmp_path)


async def _abrupt_disconnect(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, client(addr, {"role": "board"}) as board:
        for _ in range(3):
            ws = await connect(f"ws://{addr}/ws")
            await ws.send('{"type": "hello", "role": "player", "team": "left", "device": "x"}')
            ws.transport.abort()
        await board.alive()


def test_abrupt_disconnects_are_harmless(tmp_path: Path) -> None:
    run(_abrupt_disconnect, tmp_path)


# ---- device counts ---------------------------------------------------------------------------


async def _device_counts(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, client(addr, {"role": "host", "pin": PIN}) as host:

        async def counts(pred: Callable[[Msg], bool]) -> Msg:
            return await host.expect(lambda m: m["type"] == "devices" and pred(m))

        await counts(lambda m: m["hosts"] == 1)
        async with (
            client(addr, {"role": "player", "team": "left", "device": "L1"}),
            client(addr, {"role": "player", "team": "left", "device": "L2"}),
            client(addr, {"role": "player", "team": "left", "device": "L2"}),  # same phone twice
            client(addr, {"role": "player", "team": "center", "device": "C1"}) as c1,
            client(addr, {"role": "board"}),
        ):
            m = await counts(lambda m: m["boards"] == 1 and m["teams"]["center"] == 1)
            assert m["teams"] == {"left": 2, "center": 1, "right": 0}

            await c1.send({"type": "hello", "role": "player", "team": "right", "device": "C1"})
            m = await counts(lambda m: m["teams"]["right"] == 1)
            assert m["teams"] == {"left": 2, "center": 0, "right": 1}
        m = await counts(lambda m: sum(m["teams"].values()) == 0 and m["boards"] == 0)
        assert m["hosts"] == 1


def test_host_gets_connected_device_counts(tmp_path: Path) -> None:
    run(_device_counts, tmp_path)


# ---- HTTP ------------------------------------------------------------------------------------


async def _pages(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, httpx.AsyncClient(base_url=f"http://{addr}") as http:
        for path in ("/mad-xix", "/mad-xix/board", "/mad-xix/host", "/mad-xix/play"):
            r = await http.get(path)
            assert r.status_code == 200, path
            assert r.headers["content-type"].startswith("text/html")
            assert "/mad-xix/static/game.css" in r.text
        r = await http.get("/mad-xix/static/client.js")
        assert r.status_code == 200 and "MadXix" in r.text
        r = await http.get("/mad-xix/static/play.js")
        assert r.status_code == 200 and "pointerdown" in r.text
        r = await http.get("/mad-xix/teams")
        assert [t["id"] for t in r.json()["teams"]] == ["left", "center", "right"]
        assert all(isinstance(t["name"], str) and t["name"] for t in r.json()["teams"])
        r = await http.get("/mad-xix/healthz")
        assert r.json()["ok"] is True
        assert (await http.get("/mad-xix/nope")).status_code == 404


def test_pages_and_static_are_served(tmp_path: Path) -> None:
    run(_pages, tmp_path)


# ---- review regressions ----------------------------------------------------------------------


async def _fresh_clock_fields(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, client(addr, {"role": "host", "pin": PIN}) as host:
        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await host.send({"type": "open_buzzers"})
        first = await host.state(phase("open"))
        await asyncio.sleep(0.4)  # timers tick without bumping seq
        async with client(addr, {"role": "board"}) as late:
            s = await late.state(phase("open"))
        assert s["seq"] == first["seq"]
        assert s["server_time"] >= first["server_time"] + 0.3
        assert s["timer"]["remaining"] <= first["timer"]["remaining"] - 0.3


def test_reconnect_mid_timer_gets_fresh_clock_fields(tmp_path: Path) -> None:
    run(_fresh_clock_fields, tmp_path)


async def _pin_socket_limit(tmp_path: Path) -> None:
    from websockets.exceptions import ConnectionClosed

    async with game_server(tmp_path) as addr, client(addr, {"role": "host"}) as host:
        for _ in range(2):  # a fat-fingered host still gets in
            await host.send({"type": "auth", "pin": "0000"})
            assert await host.error() == "wrong host PIN"
        await host.send({"type": "auth", "pin": PIN})
        assert (await host.expect(lambda m: m["type"] == "welcome" and m["authed"]))["authed"]

        async with client(addr, {"role": "host"}) as attacker:
            for _ in range(5):
                await attacker.send({"type": "auth", "pin": "0000"})
            closed = False
            try:
                while True:
                    await asyncio.wait_for(attacker.ws.recv(), 3)
            except ConnectionClosed:
                closed = True
            assert closed
        await host.alive()


def test_pin_failures_close_the_socket(tmp_path: Path) -> None:
    run(_pin_socket_limit, tmp_path)


def _drain(conn: Any) -> list[Msg]:
    out: list[Msg] = []
    while not conn.outbox.empty():
        item = conn.outbox.get_nowait()
        if isinstance(item, str) and item.startswith("{"):
            out.append(json.loads(item))
    return out


def test_global_pin_throttle_with_growing_cooldown() -> None:
    from mad_xix.clock import ManualScheduler
    from mad_xix.engine import GameEngine
    from mad_xix.hub import GLOBAL_PIN_FAILURES, PIN_COOLDOWN_START, Hub

    async def body() -> None:
        now = [0.0]
        engine = GameEngine(make_game(), ManualScheduler())
        hub = Hub(lambda: engine, PIN, clock=lambda: now[0])

        def attempt(pin: str) -> list[Msg]:
            conn = hub.connect()  # fresh socket each time: only the global limit applies
            hub.handle_text(conn, json.dumps({"type": "hello", "role": "host", "pin": pin}))
            return _drain(conn)

        for _ in range(GLOBAL_PIN_FAILURES):
            assert {"type": "error", "message": "wrong host PIN"} in attempt("0000")
        blocked = attempt(PIN)  # even the right PIN waits out the cooldown
        assert any("too many wrong PINs" in m.get("message", "") for m in blocked)
        assert not any(m.get("authed") for m in blocked)

        now[0] += PIN_COOLDOWN_START + 1
        assert any(m.get("authed") for m in attempt(PIN))

        for _ in range(GLOBAL_PIN_FAILURES):
            attempt("0000")
        now[0] += PIN_COOLDOWN_START + 1  # second block is twice as long
        assert any("too many" in m.get("message", "") for m in attempt(PIN))
        now[0] += PIN_COOLDOWN_START
        assert any(m.get("authed") for m in attempt(PIN))

    asyncio.run(body())


async def _device_pinned(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "host", "pin": PIN}) as host,
        client(addr, {"role": "player", "team": "left", "device": "L1"}) as phone,
    ):
        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await phone.state(phase("reading"))
        await phone.send({"type": "buzz"})
        assert (await phone.expect(lambda m: m["type"] == "buzz_result"))["result"] == "early"

        await phone.send({"type": "hello", "role": "player", "team": "left", "device": "NEW"})
        assert await phone.error() == "device id can't change on this connection"

        # Switching team keeps the device (and its lockout) and moves the count.
        await phone.send({"type": "hello", "role": "player", "team": "right", "device": "L1"})
        await host.expect(lambda m: m["type"] == "devices" and m["teams"]["right"] == 1)
        await host.send({"type": "open_buzzers"})
        await phone.state(phase("open"))
        await phone.send({"type": "buzz"})
        result = (await phone.expect(lambda m: m["type"] == "buzz_result"))["result"]
        assert result in ("locked_out", "won")  # won only if 0.25 s already elapsed

        await phone.send({"type": "leave"})
        m = await host.expect(lambda m: m["type"] == "devices" and m["teams"]["right"] == 0)
        assert m["teams"] == {"left": 0, "center": 0, "right": 0}


def test_device_id_is_pinned_per_connection(tmp_path: Path) -> None:
    run(_device_pinned, tmp_path)
