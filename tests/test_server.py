"""Game server over real sockets: uvicorn on an ephemeral port, ``websockets`` clients."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from websockets.asyncio.client import ClientConnection, connect

from mad_xix import server
from mad_xix.server import Config, create_app
from mad_xix.store import GameStore
from tests.authkit import STEVE, STRANGER, FakeClerk, auth_config, session_cookie
from tests.helpers import make_game

Msg = dict[str, Any]
APPS: dict[str, Any] = {}  # host:port -> the running Starlette app (for app.state in tests)


def run(coro_fn: Callable[[Path], Coroutine[Any, Any, None]], tmp_path: Path) -> None:
    asyncio.run(asyncio.wait_for(coro_fn(tmp_path), timeout=20))


@asynccontextmanager
async def game_server(tmp_path: Path, clerk: FakeClerk | None = None) -> AsyncIterator[str]:
    """Seed a game, run the real app in this loop (Clerk faked), yield ``host:port``."""
    db = tmp_path / "game.db"
    if not db.exists():
        store = GameStore(db)
        store.set_active_game(store.create_game("Test", make_game()))
        store.close()

    fake = clerk or FakeClerk()
    app = create_app(Config(auth=auth_config(), db_path=str(db)), http_factory=fake.client)
    config = uvicorn.Config(
        app,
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
    addr = f"127.0.0.1:{port}"
    APPS[addr] = app
    try:
        yield addr
    finally:
        APPS.pop(addr, None)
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
async def client(
    addr: str, hello: Msg | None = None, *, cookie: str | None = None, origin: str | None = None
) -> AsyncIterator[Client]:
    headers = {}
    if cookie is not None:
        headers["Cookie"] = f"madxix_host={cookie}"
    if origin is not None:
        headers["Origin"] = origin
    async with connect(f"ws://{addr}/ws", additional_headers=headers) as ws:
        c = Client(ws)
        if hello is not None:
            await c.send({"type": "hello", **hello})
            await c.expect(lambda m: m["type"] == "welcome")
        yield c


def host_page(addr: str, user: str = STEVE) -> AbstractAsyncContextManager[Client]:
    """A host page signed in (session cookie) as ``user``."""
    return client(addr, {"role": "host"}, cookie=session_cookie(user))


def phase(p: str) -> Callable[[Msg], bool]:
    return lambda s: s["phase"] == p


# ---- the integration test --------------------------------------------------------------------


async def _clue_open_buzz_judge(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "board"}) as board,
        host_page(addr) as host,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
        client(
            addr, {"role": "player", "team": "center", "device": "C1", "name": "Pl C1"}
        ) as center,
    ):
        for c in (board, host, left, center):
            await c.state(phase("board"))

        # Category reveal: hidden titles are null on the board until the host reveals them.
        await host.send({"type": "reveal_category"})
        b = await board.state(lambda s: s["board"]["categories"][0]["title"] is not None)
        assert [c["title"] for c in b["board"]["categories"]][1:] == [None] * 5
        assert "single cat 1" not in json.dumps(b)

        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "reveal_all_categories"})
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


# ---- host authorization (Clerk session cookie) -----------------------------------------------


async def _host_auth(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr:
        # No cookie: a host hello gets the public view, host commands are refused.
        async with client(addr, {"role": "host"}) as anon:
            welcome = {k: v for k, v in anon.seen[-1].items() if k not in ("client", "build")}
            assert welcome == {"type": "welcome", "role": "host", "team": None, "authed": False}
            assert (await anon.state())["role"] == "public"
            await anon.send({"type": "set_control", "team": "left"})
            assert await anon.error() == "sign in as the host first"
            await anon.send({"type": "auth", "pin": "1234"})  # the old PIN message is gone
            assert "unknown message type" in await anon.error()

        # Signed in but not allowlisted, a forged cookie, or a cross-site page: same as anon.
        bad = [
            {"cookie": session_cookie(STRANGER)},
            {"cookie": session_cookie(STEVE)[:-2] + "xx"},
            {"cookie": session_cookie(STEVE), "origin": "https://evil.example"},
        ]
        for kw in bad:
            async with client(addr, {"role": "host"}, **kw) as c:
                assert c.seen[-1]["authed"] is False, kw
                await c.send({"type": "pick_clue", "cat": 0, "row": 0})
                assert await c.error() == "sign in as the host first"

        # Allowlisted session (same-origin page): the host projection and host commands.
        async with client(
            addr, {"role": "host"}, cookie=session_cookie(), origin=f"http://{addr}"
        ) as h:
            assert h.seen[-1]["authed"] is True
            assert (await h.state())["role"] == "host"
            await h.expect(lambda m: m["type"] == "devices")
            await h.send({"type": "set_control", "team": "center"})
            assert (await h.state(lambda s: s["control"] == "center"))["role"] == "host"

        # The same signed-in socket saying hello as a player is just a player.
        async with client(addr, cookie=session_cookie()) as p:
            await p.send(
                {"type": "hello", "role": "player", "team": "left", "device": "P", "name": "Pl P"}
            )
            assert (await p.expect(lambda m: m["type"] == "welcome"))["authed"] is False
            await p.send({"type": "set_control", "team": "left"})
            assert await p.error() == "that's a host action"


def test_host_role_needs_an_allowlisted_session_cookie(tmp_path: Path) -> None:
    run(_host_auth, tmp_path)


async def _role_enforcement(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        client(addr, {"role": "board"}) as board,
        client(
            addr, {"role": "player", "team": "right", "device": "R1", "name": "Pl R1"}
        ) as player,
        client(addr) as anon,
    ):
        await player.send({"type": "set_control", "team": "right"})
        assert await player.error() == "that's a host action"
        await board.send({"type": "buzz"})
        assert await board.error() == "only player phones can do that"
        await anon.send({"type": "buzz"})
        assert await anon.error() == "say hello first"
        await anon.send(
            {"type": "hello", "role": "player", "team": "nobody", "device": "x", "name": "Pl x"}
        )
        assert "team must be" in await anon.error()
        await anon.send({"type": "hello", "role": "player", "team": "left"})
        assert await anon.error() == "player needs a device id"


def test_roles_are_enforced(tmp_path: Path) -> None:
    run(_role_enforcement, tmp_path)


# ---- projections -----------------------------------------------------------------------------


async def _final_privacy(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
        client(
            addr, {"role": "player", "team": "center", "device": "C1", "name": "Pl C1"}
        ) as center,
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
        host_page(addr) as host,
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
            await ws.send(
                '{"type": "hello", "role": "player", "team": "left", "device": "x", "name": "Pl x"}'
            )
            ws.transport.abort()
        await board.alive()


def test_abrupt_disconnects_are_harmless(tmp_path: Path) -> None:
    run(_abrupt_disconnect, tmp_path)


# ---- device counts ---------------------------------------------------------------------------


async def _device_counts(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, host_page(addr) as host:

        async def counts(pred: Callable[[Msg], bool]) -> Msg:
            return await host.expect(lambda m: m["type"] == "devices" and pred(m))

        await counts(lambda m: m["hosts"] == 1)
        async with (
            client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}),
            client(addr, {"role": "player", "team": "left", "device": "L2", "name": "Pl L2"}),
            client(
                addr, {"role": "player", "team": "left", "device": "L2", "name": "Pl L2"}
            ),  # same phone twice
            client(
                addr, {"role": "player", "team": "center", "device": "C1", "name": "Pl C1"}
            ) as c1,
            client(addr, {"role": "board"}),
        ):
            m = await counts(lambda m: m["boards"] == 1 and m["teams"]["center"] == 1)
            assert m["teams"] == {"left": 2, "center": 1, "right": 0}

            await c1.send(
                {
                    "type": "hello",
                    "role": "player",
                    "team": "right",
                    "device": "C1",
                    "name": "Pl C1",
                }
            )
            m = await counts(lambda m: m["teams"]["right"] == 1)
            assert m["teams"] == {"left": 2, "center": 0, "right": 1}
        m = await counts(lambda m: sum(m["teams"].values()) == 0 and m["boards"] == 0)
        assert m["hosts"] == 1


def test_host_gets_connected_device_counts(tmp_path: Path) -> None:
    run(_device_counts, tmp_path)


# ---- host renames teams ----------------------------------------------------------------------


def _names(state: Msg) -> dict[str, str]:
    return {t["id"]: t["name"] for t in state["teams"]}


async def _team_names(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
        client(addr, {"role": "host"}) as anon,
        httpx.AsyncClient(base_url=f"http://{addr}") as http,
    ):
        await host.send({"type": "set_control", "team": "right"})
        before = await host.state(lambda s: s["control"] == "right")

        # Partial update, trimmed; other teams untouched; live state untouched.
        await host.send({"type": "set_team_names", "names": {"left": "  Sharks  "}})
        renamed = await host.state(lambda s: _names(s)["left"] == "Sharks")
        assert _names(renamed) == {"left": "Sharks", "center": "Center", "right": "Right"}
        assert renamed["control"] == "right" and renamed["phase"] == before["phase"]
        assert renamed["seq"] > before["seq"]
        assert _names(await board.state(lambda s: _names(s)["left"] == "Sharks"))["left"]
        assert _names(await left.state(lambda s: _names(s)["left"] == "Sharks"))["left"]
        r = await http.get("/mad-xix/teams")
        assert {t["id"]: t["name"] for t in r.json()["teams"]}["left"] == "Sharks"

        # Blank -> default; a 24-char name is fine.
        await host.send(
            {"type": "set_team_names", "names": {"left": " ", "right": "x" * 24, "center": None}}
        )
        s = await host.state(lambda s: _names(s)["right"] == "x" * 24)
        assert _names(s) == {"left": "Left", "center": "Center", "right": "x" * 24}

        # Bad input: an error to the sender only, nothing saved.
        for bad, why in [
            ({"center": "y" * 25}, "too long"),
            ({"middle": "Z"}, "unknown team"),
            ({"left": 7}, "must be text"),
            ("Sharks", "names must be an object"),
        ]:
            await host.send({"type": "set_team_names", "names": bad, "id": 9})
            err = await host.expect(lambda m: m["type"] == "error")
            assert why in err["message"] and err["id"] == 9, bad
        await host.alive()

        # Not the host: refused.
        await anon.send({"type": "set_team_names", "names": {"left": "Hax"}})
        assert await anon.error() == "sign in as the host first"
        await left.send({"type": "set_team_names", "names": {"left": "Hax"}})
        assert await left.error() == "that's a host action"
        await board.send({"type": "set_team_names", "names": {"left": "Hax"}})
        assert await board.error() == "that's a host action"
        await host.alive()

    # Persisted in the store.
    store = GameStore(tmp_path / "game.db")
    gid = store.active_game_id()
    assert gid is not None
    game = store.get_game(gid)
    store.close()
    assert {t: game.team_name(t) for t in ("left", "center", "right")} == {
        "left": "Left",
        "center": "Center",
        "right": "x" * 24,
    }
    assert not [m for m in board.seen if m["type"] == "error" and "long" in m["message"]]


def test_host_sets_team_names(tmp_path: Path) -> None:
    run(_team_names, tmp_path)


# ---- host switches the active game ----------------------------------------------------------


def _seed_two_games(tmp_path: Path) -> tuple[int, int]:
    store = GameStore(tmp_path / "game.db")
    first = store.create_game("Test", make_game())
    other = make_game()
    other.team_names["left"] = "Otters"
    second = store.create_game("Other", other)
    store.set_active_game(first)
    store.close()
    return first, second


def _score(state: Msg, team: str) -> int:
    return int({t["id"]: t["score"] for t in state["teams"]}[team])


def _games(m: Msg) -> list[tuple[int, str, bool]]:
    return [(g["id"], g["name"], g["active"]) for g in m["games"]]


async def _switch_game(tmp_path: Path) -> None:
    first, second = _seed_two_games(tmp_path)
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
        client(addr, {"role": "host"}) as anon,
    ):
        # Authed host gets the list on hello.
        listed = await host.expect(lambda m: m["type"] == "games")
        assert _games(listed) == [(first, "Test", True), (second, "Other", False)]

        # Score something on the first game.
        await host.send({"type": "adjust_score", "team": "center", "delta": 600})
        await host.state(lambda s: _score(s, "center") == 600)

        # Refused for everyone but the authed host; bad ids are errors.
        await anon.send({"type": "set_active_game", "game_id": second})
        assert await anon.error() == "sign in as the host first"
        await left.send({"type": "set_active_game", "game_id": second})
        assert await left.error() == "that's a host action"
        await board.send({"type": "set_active_game", "game_id": second})
        assert await board.error() == "that's a host action"
        await host.send({"type": "set_active_game", "game_id": 999, "id": 4})
        err = await host.expect(lambda m: m["type"] == "error")
        assert err == {"type": "error", "message": "no such game", "id": 4}
        for bad in ("2", None, True, 1.5):
            await host.send({"type": "set_active_game", "game_id": bad})
            assert await host.error() == "game_id must be a whole number", bad

        # Switch: everyone gets the new game's state; hosts get the new list.
        await host.send({"type": "set_active_game", "game_id": second})
        s = await host.state(lambda s: _names(s)["left"] == "Otters")
        assert _score(s, "center") == 0
        await board.state(lambda s: _names(s)["left"] == "Otters")
        await left.state(lambda s: _names(s)["left"] == "Otters")
        switched = await host.expect(lambda m: m["type"] == "games")
        assert _games(switched) == [(first, "Test", False), (second, "Other", True)]

        # Switch back: the first game's live state resumes.
        await host.send({"type": "set_active_game", "game_id": first})
        back = await host.state(lambda s: _names(s)["left"] == "Left")
        assert _score(back, "center") == 600
        await board.state(lambda s: _score(s, "center") == 600)
        assert _games(await host.expect(lambda m: m["type"] == "games"))[0][2] is True
        await host.alive()

    # Only the authed host ever got a games list.
    for c in (board, left, anon):
        assert not [m for m in c.seen if m["type"] == "games"]
    store = GameStore(tmp_path / "game.db")
    assert store.active_game_id() == first
    store.close()


def test_host_switches_active_game(tmp_path: Path) -> None:
    run(_switch_game, tmp_path)


async def _games_follow_mcp_switch(tmp_path: Path) -> None:
    _first, second = _seed_two_games(tmp_path)
    async with game_server(tmp_path) as addr, host_page(addr) as host:
        await host.expect(lambda m: m["type"] == "games")
        # A switch made outside the hub (the MCP tool calls the same ActiveGame.switch).
        APPS[addr].state.active.switch(second)
        await host.state(lambda s: _names(s)["left"] == "Otters")
        m = await host.expect(lambda m: m["type"] == "games")
        assert [g["id"] for g in m["games"] if g["active"]] == [second]


def test_games_list_follows_a_switch_made_outside_the_hub(tmp_path: Path) -> None:
    run(_games_follow_mcp_switch, tmp_path)


# ---- HTTP ------------------------------------------------------------------------------------


async def _pages(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, httpx.AsyncClient(base_url=f"http://{addr}") as http:
        for path in ("/mad-xix", "/mad-xix/board", "/mad-xix/host", "/mad-xix/play"):
            r = await http.get(path)
            assert r.status_code == 200, path
            assert r.headers["content-type"].startswith("text/html")
            assert "/mad-xix/static/game.css" in r.text
            # Stale-cache guard: pages stamp scripts with a content hash, statics are no-cache.
            assert r.headers["cache-control"] == "no-cache"
            if path != "/mad-xix":  # the chooser loads no scripts
                assert re.search(r'"/mad-xix/static/client\.js\?v=[0-9a-f]{10}"', r.text), path
        r = await http.get("/mad-xix/static/client.js")
        assert r.status_code == 200 and "MadXix" in r.text
        assert r.headers["cache-control"] == "no-cache"
        r = await http.get("/mad-xix/static/play.js")
        assert r.status_code == 200 and "pointerdown" in r.text
        r = await http.get("/mad-xix/static/host.js")
        assert r.status_code == 200 and "set_wager" in r.text and "confirm(" not in r.text
        r = await http.get("/mad-xix/teams")
        assert [t["id"] for t in r.json()["teams"]] == ["left", "center", "right"]
        assert all(isinstance(t["name"], str) and t["name"] for t in r.json()["teams"])
        r = await http.get("/mad-xix/healthz")
        assert r.json()["ok"] is True
        assert (await http.get("/mad-xix/nope")).status_code == 404


def test_pages_and_static_are_served(tmp_path: Path) -> None:
    run(_pages, tmp_path)


async def _audio_files(tmp_path: Path) -> None:
    audio = tmp_path / "audio"
    audio.mkdir()
    for name in ("buzz.wav", "buzz.mp3", "think.wav", "phone-won.m4a", "fanfare.ogg", "nope.m4a"):
        (audio / name).write_bytes(b"fake " + name.encode())
    (audio / "README.md").write_text("x")
    async with game_server(tmp_path) as addr, httpx.AsyncClient(base_url=f"http://{addr}") as http:
        r = await http.get("/mad-xix/audio")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
        cues = r.json()["cues"]
        # Only known cues with a supported extension; mp3 beats wav, ogg and odd names ignored.
        assert set(cues) == {"buzz", "think", "phone-won"}
        assert re.fullmatch(r"/mad-xix/static/audio/buzz\.mp3\?v=[0-9a-f]{10}", cues["buzz"])
        assert cues["think"].startswith("/mad-xix/static/audio/think.wav?v=")
        types = {"buzz": "audio/mpeg", "think": "audio/wav", "phone-won": "audio/mp4"}
        for cue, ctype in types.items():
            r = await http.get(cues[cue])
            assert r.status_code == 200, cue
            assert r.headers["content-type"] == ctype
            assert r.headers["cache-control"] == "no-cache"
        # The hash follows the content: replacing a file changes its URL.
        (audio / "phone-won.m4a").write_bytes(b"new take")
        r = await http.get("/mad-xix/audio")
        assert r.json()["cues"]["phone-won"] != cues["phone-won"]
        # Replacing the preferred file with a better format switches to it.
        (audio / "buzz.m4a").write_bytes(b"m4a")
        r = await http.get("/mad-xix/audio")
        assert r.json()["cues"]["buzz"].startswith("/mad-xix/static/audio/buzz.m4a?v=")
        assert (await http.get("/mad-xix/static/audio/missing.m4a")).status_code == 404


def test_audio_manifest_and_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "AUDIO_DIR", tmp_path / "audio")
    run(_audio_files, tmp_path)


async def _audio_none(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, httpx.AsyncClient(base_url=f"http://{addr}") as http:
        assert (await http.get("/mad-xix/audio")).json() == {"cues": {}}


def test_audio_manifest_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "audio"
    empty.mkdir()
    monkeypatch.setattr(server, "AUDIO_DIR", empty)
    run(_audio_none, tmp_path)


# ---- review regressions ----------------------------------------------------------------------


async def _fresh_clock_fields(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, host_page(addr) as host:
        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "reveal_all_categories"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await host.send({"type": "open_buzzers"})
        first = await host.state(phase("open"))
        await asyncio.sleep(0.4)  # timers tick without bumping seq
        async with client(addr, {"role": "board"}) as late:
            s = await late.state(phase("open"))
        assert s["seq"] == first["seq"]
        assert s["server_time"] >= first["server_time"] + 0.3
        assert s["timer"]["remaining"] <= first["timer"]["remaining"] - 0.3


async def _held_buzz(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
    ):
        await host.send({"type": "adjust_score", "team": "left", "delta": 3000})
        await host.send({"type": "set_setting", "key": "level_delay", "seconds": 2})
        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "reveal_all_categories"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await host.state(phase("reading"))
        await host.send({"type": "open_buzzers"})
        opened = await left.state(phase("open"))
        assert opened["hold"]["team"] == "left" and 0 < opened["hold"]["remaining"] <= 2.0
        await left.send({"type": "buzz", "id": 7})
        held = await left.expect(lambda m: m["type"] == "buzz_result")
        assert held["result"] == "held" and held["locked_until"] is None and held["id"] == 7


def test_held_buzz_over_websockets(tmp_path: Path) -> None:
    run(_held_buzz, tmp_path)


def test_reconnect_mid_timer_gets_fresh_clock_fields(tmp_path: Path) -> None:
    run(_fresh_clock_fields, tmp_path)


async def _device_pinned(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as phone,
    ):
        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "reveal_all_categories"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await phone.state(phase("reading"))
        await phone.send({"type": "buzz"})
        assert (await phone.expect(lambda m: m["type"] == "buzz_result"))["result"] == "early"

        await phone.send(
            {"type": "hello", "role": "player", "team": "left", "device": "NEW", "name": "Pl NEW"}
        )
        assert await phone.error() == "device id can't change on this connection"

        # A clue has been picked: switching team is refused (Z91-1037)...
        await phone.send(
            {"type": "hello", "role": "player", "team": "right", "device": "L1", "name": "Pl L1"}
        )
        assert await phone.error() == "teams are locked once the game starts"
        # ...but a rename on the same team keeps the device (and its lockout).
        await phone.send(
            {"type": "hello", "role": "player", "team": "left", "device": "L1", "name": "Pl Lou"}
        )
        await host.expect(lambda m: m["type"] == "devices" and m["names"]["left"] == ["Pl Lou"])
        await host.send({"type": "open_buzzers"})
        await phone.state(phase("open"))
        await phone.send({"type": "buzz"})
        result = (await phone.expect(lambda m: m["type"] == "buzz_result"))["result"]
        assert result in ("locked_out", "won")  # won only if the 1 s lockout elapsed

        await phone.send({"type": "leave"})
        m = await host.expect(lambda m: m["type"] == "devices" and m["teams"]["left"] == 0)
        assert m["teams"] == {"left": 0, "center": 0, "right": 0}


def test_device_id_is_pinned_per_connection(tmp_path: Path) -> None:
    run(_device_pinned, tmp_path)


# ---- join QR on the board --------------------------------------------------------------------


async def _join_qr(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
        client(addr, {"role": "host"}) as anon,
        httpx.AsyncClient(base_url=f"http://{addr}") as http,
    ):
        # The QR image: SVG for <public url>/mad-xix/play, no-cache.
        r = await http.get("/mad-xix/join.svg")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/svg+xml")
        assert r.headers["cache-control"] == "no-cache"
        assert r.text.startswith("<svg") and "viewBox" in r.text
        assert r.content == server.join_qr_svg("http://127.0.0.1:8911")

        # Off by default, stamped on every state.
        assert (await board.state())["join_qr"] is False
        await host.state(lambda s: s["join_qr"] is False)

        # Only the authed host can toggle it; bad input is an error to the sender.
        await anon.send({"type": "show_join_qr", "show": True})
        assert await anon.error() == "sign in as the host first"
        await left.send({"type": "show_join_qr", "show": True})
        assert await left.error() == "that's a host action"
        await board.send({"type": "show_join_qr", "show": True})
        assert await board.error() == "that's a host action"
        for bad in ("yes", 1, None):
            await host.send({"type": "show_join_qr", "show": bad})
            assert await host.error() == "show must be true or false", bad

        # Host toggles it: everyone gets it (phones just ignore it); live state is untouched.
        before = APPS[addr].state.active.engine.state.seq
        await host.send({"type": "show_join_qr", "show": True})
        assert (await board.state(lambda s: s["join_qr"]))["phase"] == "board"
        await host.state(lambda s: s["join_qr"] is True)
        await left.state(lambda s: s["join_qr"] is True)
        engine = APPS[addr].state.active.engine
        assert engine.state.seq == before
        assert "join_qr" not in json.dumps(engine.snapshot())

        # A category reveal clears it (it can go back up); picking a clue hides it.
        await host.send({"type": "reveal_all_categories"})
        await board.state(
            lambda s: s["join_qr"] is False and s["board"]["categories"][5]["title"] is not None
        )
        await host.send({"type": "show_join_qr", "show": True})
        await board.state(lambda s: s["join_qr"] is True)
        await host.send({"type": "set_control", "team": "left"})
        await board.state(lambda s: s["control"] == "left")
        assert APPS[addr].state.hub.join_qr is True
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        picked = await board.state(phase("reading"))
        assert picked["join_qr"] is False

        # Not while a clue is up; fine again once back on the board.
        await host.send({"type": "show_join_qr", "show": True})
        assert await host.error() == "the join QR can only go up between clues"
        await host.send({"type": "cancel_clue"})
        await board.state(phase("board"))
        await host.send({"type": "show_join_qr", "show": True})
        await board.state(lambda s: s["join_qr"] is True)
        await host.send({"type": "show_join_qr", "show": False})
        await board.state(lambda s: s["join_qr"] is False)
        await host.alive()


def test_host_toggles_join_qr(tmp_path: Path) -> None:
    run(_join_qr, tmp_path)


# ---- pregame tutorial on the board -------------------------------------------------------------


async def _tutorial(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Pl L1"}) as left,
        client(addr, {"role": "host"}) as anon,
    ):
        engine = APPS[addr].state.active.engine
        hub = APPS[addr].state.hub
        await host.send({"type": "reset_game"})
        await board.state(lambda s: s["board"]["categories"][0]["title"] is None)

        assert (await board.state())["tutorial"] is None

        await anon.send({"type": "show_tutorial", "show": True})
        assert await anon.error() == "sign in as the host first"
        await left.send({"type": "show_tutorial", "show": True})
        assert await left.error() == "that's a host action"
        await board.send({"type": "show_tutorial", "show": True})
        assert await board.error() == "that's a host action"
        for bad in ("yes", 1, None):
            await host.send({"type": "show_tutorial", "show": bad})
            assert await host.error() == "show must be true or false", bad

        before = engine.state.seq
        await host.send({"type": "show_tutorial", "show": True})
        stamp = {"early_lockout": 1.0}
        await board.state(lambda s: s["tutorial"] == stamp)
        await host.state(lambda s: s["tutorial"] == stamp)
        await left.state(lambda s: s["tutorial"] == stamp)
        assert engine.state.seq == before
        assert "tutorial" not in json.dumps(engine.snapshot())

        await host.send({"type": "set_setting", "key": "early_lockout", "value": 1.5})
        await board.state(lambda s: s["tutorial"] == {"early_lockout": 1.5})

        # Exclusive with the join QR.
        await host.send({"type": "show_join_qr", "show": True})
        await board.state(lambda s: s["join_qr"] is True and s["tutorial"] is None)
        await host.send({"type": "show_tutorial", "show": True})
        await board.state(lambda s: s["join_qr"] is False and s["tutorial"] is not None)

        # A category reveal clears it; it can go up again before the first pick.
        await host.send({"type": "reveal_category"})
        await board.state(lambda s: s["tutorial"] is None and s["join_qr"] is False)
        await host.send({"type": "show_tutorial", "show": True})
        await board.state(lambda s: s["tutorial"] is not None)
        await host.send({"type": "reveal_all_categories"})
        await board.state(lambda s: s["tutorial"] is None)

        # A pick clears it; not while a clue is up.
        await host.send({"type": "show_tutorial", "show": True})
        await board.state(lambda s: s["tutorial"] is not None)
        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await board.state(lambda s: s["phase"] == "reading" and s["tutorial"] is None)
        await host.send({"type": "show_tutorial", "show": True})
        assert await host.error() == "the tutorial plays before the game starts"

        # Cancelling the very first pick un-starts the game, so it is allowed again.
        await host.send({"type": "cancel_clue"})
        await board.state(phase("board"))
        assert not engine.started
        await host.send({"type": "show_tutorial", "show": True})
        await board.state(lambda s: s["tutorial"] is not None)

        # Once a clue has been played the game has started: refused until a reset.
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await board.state(phase("reading"))
        await host.send({"type": "kill_clue"})
        await host.send({"type": "back_to_board"})
        await board.state(phase("board"))
        assert engine.started
        await host.send({"type": "show_tutorial", "show": True})
        assert await host.error() == "the tutorial plays before the game starts"
        await host.send({"type": "reset_game"})
        await board.state(lambda s: s["board"]["categories"][0]["title"] is None)
        await host.send({"type": "show_tutorial", "show": True})
        await board.state(lambda s: s["tutorial"] is not None)
        assert hub.tutorial is True

        await host.send({"type": "show_tutorial", "show": False})
        await board.state(lambda s: s["tutorial"] is None)
        await host.alive()


def test_host_toggles_tutorial(tmp_path: Path) -> None:
    run(_tutorial, tmp_path)


async def _page_theme(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr:
        empty = re.compile(r'<style id="theme">\s*</style>')
        async with httpx.AsyncClient() as http:
            for path in ("/mad-xix", "/mad-xix/board", "/mad-xix/play", "/mad-xix/host"):
                r = await http.get(f"http://{addr}{path}")
                assert empty.search(r.text), path
                assert "--theme-" not in r.text
            active = APPS[addr].state.active
            active.edit_content(lambda g: g.theme.update(accent="#c8102e"))
            for path in ("/mad-xix", "/mad-xix/board", "/mad-xix/play", "/mad-xix/host"):
                r = await http.get(f"http://{addr}{path}")
                assert "--theme-accent:#c8102e" in r.text, path
                assert r.headers["cache-control"] == "no-cache"
            active.edit_content(lambda g: g.theme.update(board="#0b5d3b"))
            for path in ("/mad-xix/board", "/mad-xix/play"):
                r = await http.get(f"http://{addr}{path}")
                assert "--theme-board:#0b5d3b" in r.text, path
                for slot in ("board_light", "board_deep", "ink", "control"):
                    assert f"--theme-{slot}:" in r.text, (path, slot)
            active.edit_content(lambda g: g.theme.clear())
            r = await http.get(f"http://{addr}/mad-xix/board")
            assert empty.search(r.text)


def test_page_shell_renders_active_theme(tmp_path: Path) -> None:
    run(_page_theme, tmp_path)
