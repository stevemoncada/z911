"""The `make seed-demo` content: complete, valid, idempotent, and active."""

from __future__ import annotations

from pathlib import Path

from mad_xix.demo import DEMO_GAME_NAME, demo_game, seed_demo
from mad_xix.store import GameStore


def test_demo_game_is_complete() -> None:
    game = demo_game()
    assert game.validate() == []
    assert not any(w.startswith("tiebreaker: missing") for w in game.warnings())  # authored
    assert any(cat.intro for cat in game.single.categories)  # category intro lines
    assert not any(cat.clues[0].note for cat in game.single.categories)  # not in row-1 notes
    clues = [c for rnd in (game.single, game.double) for cat in rnd.categories for c in cat.clues]
    longest = max(len(c.clue) for c in clues)
    assert longest > 250  # exercises the Board's auto-fit


def test_seed_demo_is_active_fresh_and_idempotent(tmp_path: Path) -> None:
    store = GameStore(tmp_path / "game.db")
    other = store.create_game("Main")
    store.set_active_game(other)
    gid = seed_demo(store)
    assert store.active_game_id() == gid
    assert store.load_live_state(gid) is None
    store.save_live_state(gid, {"seq": 3})
    assert seed_demo(store) == gid
    assert store.load_live_state(gid) is None
    assert [g.name for g in store.list_games()] == ["Main", DEMO_GAME_NAME]
    assert store.get_game(gid).final.category == "Inventions"
