"""Player names (delta D3): validation, ``buzzed_player`` in projections, clearing, hub wiring."""

from __future__ import annotations

from pathlib import Path

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import PLAYER_NAME_RULE, is_player_name, normalize_player_name
from mad_xix.engine import BuzzResult, GameEngine, Phase
from tests.helpers import make_game, open_clue
from tests.test_server import Msg, client, game_server, host_page, phase, run

# ---- validation ------------------------------------------------------------------------------

ACCEPTED = ["Bob", "a", "Steve M", "Mary Jo Smith", "X1", "007", "A" * 20, "B 2 c 3"]
REJECTED = [
    "",
    " ",
    "A" * 21,
    "Bob  Smith",  # double space (strict rule; normalize collapses it)
    " Bob",
    "Bob ",
    "José",
    "Zoë",
    "Bob 🎉",
    "🎉",
    "Bob-Smith",
    "O'Brien",
    "Bob_1",
    "Bob\tSmith",
    "Bob\nSmith",
    "Ｂｏｂ",  # fullwidth letters
    "١٢٣",  # Arabic-Indic digits (str.isdigit would say yes)
]


@pytest.mark.parametrize("name", ACCEPTED)
def test_valid_names_pass_the_strict_rule(name: str) -> None:
    assert is_player_name(name)
    assert normalize_player_name(name) == name


@pytest.mark.parametrize("name", REJECTED)
def test_invalid_names_fail_the_strict_rule(name: str) -> None:
    assert not is_player_name(name)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Bob  ", "Bob"),
        ("Bob   Smith", "Bob Smith"),
        ("  Mary  Jo   Smith ", "Mary Jo Smith"),
        (" " + "A" * 20 + " ", "A" * 20),
        ("", None),
        ("    ", None),
        ("A" * 21, None),
        ("José", None),
        ("Bob 🎉", None),
        ("Bob\tSmith", None),
        ("Bob-Smith", None),
        (None, None),
        (42, None),
        (["Bob"], None),
    ],
)
def test_normalize_trims_and_collapses_then_validates(raw: object, expected: str | None) -> None:
    assert normalize_player_name(raw) == expected


# ---- engine + projections --------------------------------------------------------------------


def test_buzz_records_player_in_both_projections(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    assert engine.buzz("center", "c-phone", "Bob") == BuzzResult.WON
    assert engine.state.current is not None
    assert engine.state.current.buzzed_player == "Bob"
    for view in (
        engine.projection("host"),
        engine.projection("public"),
        engine.projection("public", "left"),
    ):
        assert view["current"]["buzzed_team"] == "center"
        assert view["current"]["buzzed_player"] == "Bob"


def test_losing_buzz_does_not_overwrite_player(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    engine.buzz("center", "c-phone", "Bob")
    assert engine.buzz("left", "l-phone", "Ann") == BuzzResult.TOO_LATE
    assert engine.projection("public")["current"]["buzzed_player"] == "Bob"


def test_player_clears_on_wrong_and_rebound_records_new_one(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    engine.buzz("center", "c-phone", "Bob")
    engine.judge(False)
    assert engine.state.phase == Phase.OPEN
    assert engine.projection("public")["current"]["buzzed_player"] is None
    assert engine.projection("host")["current"]["buzzed_player"] is None
    engine.buzz("right", "r-phone", "Cy")
    assert engine.projection("public")["current"]["buzzed_player"] == "Cy"


def test_undo_restores_and_clears_with_buzzed_team(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    engine.buzz("center", "c-phone", "Bob")
    engine.judge(False)
    engine.undo()  # back to Bob answering
    cur = engine.projection("public")["current"]
    assert (cur["buzzed_team"], cur["buzzed_player"]) == ("center", "Bob")


def test_daily_double_has_no_buzzed_player(engine: GameEngine) -> None:
    engine.pick_clue(5, 4)  # SINGLE_DD
    engine.set_wager(500)
    engine.open_buzzers()
    cur = engine.projection("public")["current"]
    assert cur["buzzed_team"] == "left" and cur["buzzed_player"] is None


def test_buzz_without_player_is_none(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    engine.buzz("center", "c-phone")
    assert engine.projection("public")["current"]["buzzed_player"] is None


def test_snapshot_round_trip_and_back_compat(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    engine.buzz("center", "c-phone", "Bob")
    snap = engine.snapshot()
    restored = GameEngine.restore(make_game(), ManualScheduler(), snap)
    assert restored.state.current is not None
    assert restored.state.current.buzzed_player == "Bob"

    del snap["current"]["buzzed_player"]  # a snapshot from before this field existed
    old = GameEngine.restore(make_game(), ManualScheduler(), snap)
    assert old.state.current is not None
    assert old.state.current.buzzed_team == "center"
    assert old.state.current.buzzed_player is None
    assert old.projection("public")["current"]["buzzed_player"] is None


def test_apply_buzz_passes_player(engine: GameEngine) -> None:
    open_clue(engine, 0, 0)
    engine.apply({"type": "buzz", "team": "right", "device": "r", "player": "Dee"})
    assert engine.projection("host")["current"]["buzzed_player"] == "Dee"


# ---- hub / server ----------------------------------------------------------------------------


def _player(team: str, device: str, name: object) -> Msg:
    return {"type": "hello", "role": "player", "team": team, "device": device, "name": name}


async def _hello_validates_names(tmp_path: Path) -> None:
    async with game_server(tmp_path) as addr, client(addr) as anon:
        for bad in ["", "   ", "A" * 21, "José", "Bob 🎉", "Bob-1", 7, None]:
            await anon.send(_player("left", "x", bad))
            assert await anon.error() == PLAYER_NAME_RULE
        missing = _player("left", "x", "")
        del missing["name"]
        await anon.send(missing)
        assert await anon.error() == PLAYER_NAME_RULE
        await anon.send(_player("left", "x", "  Bob   Smith "))
        welcome = await anon.expect(lambda m: m["type"] in ("welcome", "error"))
        welcome.pop("client"), welcome.pop("build")
        assert welcome == {"type": "welcome", "role": "player", "team": "left", "authed": False}


def test_hello_validates_player_names(tmp_path: Path) -> None:
    run(_hello_validates_names, tmp_path)


async def _buzz_carries_name(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(
            addr, {"role": "player", "team": "center", "device": "C1", "name": " Big  Al "}
        ) as c,
        client(addr, {"role": "player", "team": "left", "device": "L1", "name": "Ann"}) as left,
    ):
        names = await host.expect(
            lambda m: m["type"] == "devices" and m["teams"]["center"] == 1 and m["teams"]["left"]
        )
        assert names["names"] == {"left": ["Ann"], "center": ["Big Al"], "right": []}

        await host.send({"type": "set_control", "team": "left"})
        await host.send({"type": "reveal_all_categories"})
        await host.send({"type": "pick_clue", "cat": 0, "row": 0})
        await host.state(phase("reading"))
        await host.send({"type": "open_buzzers"})
        await c.state(phase("open"))
        # A forged name in the command is ignored: it always comes from the hello.
        await c.send({"type": "buzz", "player": "Mallory", "name": "Mallory"})
        await c.expect(lambda m: m["type"] == "buzz_result" and m["result"] == "won")
        for who in (board, host, left):
            s = await who.state(phase("answering"))
            assert s["current"]["buzzed_team"] == "center"
            assert s["current"]["buzzed_player"] == "Big Al"

        await host.send({"type": "judge", "correct": False})
        s = await board.state(phase("open"))
        assert s["current"]["buzzed_player"] is None

        # Re-hello renames the phone; the next buzz uses the new name.
        await left.send(_player("left", "L1", "Annie"))
        await left.expect(lambda m: m["type"] == "welcome")
        await left.send({"type": "buzz"})
        await left.expect(lambda m: m["type"] == "buzz_result" and m["result"] == "won")
        s = await board.state(phase("answering"))
        assert (s["current"]["buzzed_team"], s["current"]["buzzed_player"]) == ("left", "Annie")


def test_buzz_carries_player_name_to_every_view(tmp_path: Path) -> None:
    run(_buzz_carries_name, tmp_path)
