"""`make seed-rehearsal-game`: the Rehearsal game loads via the MCP tools, valid and active."""

from __future__ import annotations

import asyncio
from pathlib import Path

from mad_xix.clock import ManualScheduler
from mad_xix.rehearsal import (
    REHEARSAL_GAME_NAME,
    all_secrets,
    load_rehearsal,
    response_text,
)
from mad_xix.store import GameStore, open_active_engine


def test_rehearsal_loads_valid_active_and_idempotent(tmp_path: Path) -> None:
    store = GameStore(tmp_path / "game.db")
    store.set_active_game(store.create_game("Other"))
    active = open_active_engine(store, ManualScheduler())
    out = asyncio.run(load_rehearsal(active))
    assert out["validate_game"]["ready"] is True
    assert out["validate_game"]["warnings"] == []
    gid = store.game_id_by_name(REHEARSAL_GAME_NAME)
    assert store.active_game_id() == gid == active.game_id
    game = store.get_game(gid)
    assert game.validate() == []
    assert game.tiebreaker.playable
    assert game.single.categories[0].intro.startswith("Intro S1:")
    assert all(cat.intro for rid in ("single", "double") for cat in game.round(rid).categories)
    assert game.single.clue(0, 0).note == "Host-only note S1-$200"
    assert game.single.daily_double_cells() == [(2, 3)]
    assert sorted(game.double.daily_double_cells()) == [(1, 2), (4, 4)]
    assert game.double.clue(5, 4).response == response_text("double", 6, 5)
    asyncio.run(load_rehearsal(active))  # re-run: same game, still one Rehearsal
    assert [g.name for g in store.list_games()] == ["Other", REHEARSAL_GAME_NAME]
    assert len(set(all_secrets())) == len(all_secrets()) == 135
    store.close()


def test_activate_fallback_switches_by_name_or_id(tmp_path: Path) -> None:
    from mad_xix.activate import main

    db = tmp_path / "game.db"
    store = GameStore(db)
    a, b = store.create_game("Rehearsal"), store.create_game("MAD XIX")
    store.set_active_game(a)
    store.close()
    import os

    os.environ["MAD_XIX_DB"] = str(db)
    try:
        main(["MAD", "XIX"])
        assert GameStore(db).active_game_id() == b
        main([str(a)])
        assert GameStore(db).active_game_id() == a
    finally:
        del os.environ["MAD_XIX_DB"]
