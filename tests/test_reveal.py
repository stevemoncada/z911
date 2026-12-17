"""Category reveal: titles hidden at the start of Single and Double, revealed left to right."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import NUM_CATEGORIES, Game
from mad_xix.engine import (
    HOST_COMMANDS,
    PLAYER_COMMANDS,
    GameEngine,
    GameError,
    LiveState,
    Phase,
)
from tests.helpers import clear_round, play_correct


@pytest.fixture
def fresh(game: Game, sched: ManualScheduler) -> GameEngine:
    """A brand-new game: nothing revealed yet (unlike the shared ``engine`` fixture)."""
    return GameEngine(game, sched, rng=random.Random(7))


def public_titles(e: GameEngine, team: Any = None) -> list[str | None]:
    return [c["title"] for c in e.projection("public", team)["board"]["categories"]]


def assert_hidden_titles_private(e: GameEngine) -> None:
    """No public view (board or any phone) contains a title that hasn't been revealed."""
    rid = e.state.round
    assert rid != "final"
    titles = [c.title for c in e.game.round(rid).categories]
    hidden = titles[e.state.categories_revealed :]
    for team in (None, "left", "center", "right"):
        text = json.dumps(e.projection("public", team))
        assert "SECRET" not in text
        for t in hidden:
            assert t not in text, (t, text)


def test_fresh_game_starts_hidden(fresh: GameEngine) -> None:
    assert LiveState().categories_revealed == 0
    assert fresh.state.categories_revealed == 0
    assert fresh.revealing_categories
    assert public_titles(fresh) == [None] * NUM_CATEGORIES
    host = fresh.projection("host")
    assert [c["title"] for c in host["board"]["categories"]] == [
        f"single cat {c}" for c in range(NUM_CATEGORIES)
    ]
    assert host["reveal"] == {
        "revealed": 0,
        "next": 0,
        "next_title": "single cat 0",
        "last": None,
        "last_title": None,
        "intro": None,
    }
    # Value tiles still show as usual.
    cell = fresh.projection("public")["board"]["categories"][2]["cells"][0]
    assert cell == {"value": 200, "available": True}
    assert_hidden_titles_private(fresh)


def test_reveal_sequence_left_to_right(fresh: GameEngine) -> None:
    for n in range(1, NUM_CATEGORIES + 1):
        fresh.reveal_category()
        assert fresh.state.categories_revealed == n
        titles = public_titles(fresh)
        assert titles[:n] == [f"single cat {c}" for c in range(n)]
        assert titles[n:] == [None] * (NUM_CATEGORIES - n)
        assert_hidden_titles_private(fresh)
        cue = fresh.projection("host")["reveal"]
        assert cue["revealed"] == n
        assert cue["last"] == n - 1
        assert cue["last_title"] == f"single cat {n - 1}"
        # The intro line is the just-revealed category's own intro (host only).
        assert cue["intro"] == f"SECRET-INTRO single {n - 1}"
        if n < NUM_CATEGORIES:
            assert cue["next"] == n and cue["next_title"] == f"single cat {n}"
        else:
            assert cue["next"] is None and cue["next_title"] is None
    assert not fresh.revealing_categories
    with pytest.raises(GameError, match="already revealed"):
        fresh.reveal_category()
    with pytest.raises(GameError, match="already revealed"):
        fresh.reveal_all_categories()


def test_reveal_all_shows_the_rest(fresh: GameEngine) -> None:
    fresh.reveal_category()
    fresh.reveal_all_categories()
    assert fresh.state.categories_revealed == NUM_CATEGORIES
    assert None not in public_titles(fresh)
    assert fresh.projection("host")["reveal"]["last_title"] == "single cat 5"


def test_empty_intro_is_none(fresh: GameEngine) -> None:
    fresh.game.single.categories[0].intro = ""
    fresh.reveal_category()
    assert fresh.projection("host")["reveal"]["intro"] is None


def test_row1_note_is_not_the_intro(fresh: GameEngine) -> None:
    """The row-1 clue's note is a plain host aside again; it never feeds the reveal cue."""
    cat = fresh.game.single.categories[0]
    cat.intro = ""
    cat.clues[0].note = "row-1 aside"
    fresh.reveal_category()
    assert fresh.projection("host")["reveal"]["intro"] is None
    cat.intro = "Each response is one word."
    assert fresh.projection("host")["reveal"]["intro"] == "Each response is one word."


def test_intro_is_host_only(fresh: GameEngine) -> None:
    fresh.reveal_all_categories()
    for team in (None, "left", "center", "right"):
        text = json.dumps(fresh.projection("public", team))
        assert "SECRET-INTRO" not in text
        assert "intro" not in text
    assert "SECRET-INTRO single 5" in json.dumps(fresh.projection("host"))


def test_pick_refused_until_all_revealed(fresh: GameEngine) -> None:
    fresh.set_control("left")  # setting who picks works during the reveal
    for _ in range(NUM_CATEGORIES - 1):
        fresh.reveal_category()
        with pytest.raises(GameError, match="reveal the categories first"):
            fresh.pick_clue(0, 0)
    fresh.set_control("center")
    assert fresh.state.control == "center"
    fresh.reveal_category()
    fresh.pick_clue(0, 0)
    assert fresh.state.phase == Phase.READING
    with pytest.raises(GameError):  # not from a clue
        fresh.reveal_category()


def test_commands_are_host_only_and_routed(fresh: GameEngine) -> None:
    assert {"reveal_category", "reveal_all_categories"} <= HOST_COMMANDS
    assert not {"reveal_category", "reveal_all_categories"} & PLAYER_COMMANDS
    fresh.apply({"type": "reveal_category"})
    assert fresh.state.categories_revealed == 1
    fresh.apply({"type": "reveal_all_categories"})
    assert fresh.state.categories_revealed == NUM_CATEGORIES


def test_reset_game_hides_titles_again(engine: GameEngine) -> None:
    play_correct(engine, "left", 0, 0)
    engine.reset_game()
    assert engine.state.categories_revealed == 0
    assert public_titles(engine) == [None] * NUM_CATEGORIES
    with pytest.raises(GameError, match="reveal the categories first"):
        engine.pick_clue(0, 0)


def test_double_round_starts_hidden(engine: GameEngine) -> None:
    clear_round(engine)  # cleared board advances to Double
    assert engine.state.round == "double"
    assert engine.state.categories_revealed == 0
    assert public_titles(engine) == [None] * NUM_CATEGORIES
    assert_hidden_titles_private(engine)
    cue = engine.projection("host")["reveal"]
    assert cue["next_title"] == "double cat 0"
    engine.reveal_category()
    assert engine.projection("host")["reveal"]["intro"] == "SECRET-INTRO double 0"
    assert_hidden_titles_private(engine)


def test_end_round_to_double_resets(engine: GameEngine) -> None:
    engine.end_round()
    assert engine.state.round == "double"
    assert engine.state.categories_revealed == 0
    with pytest.raises(GameError, match="reveal the categories first"):
        engine.pick_clue(0, 0)
    engine.reveal_all_categories()
    engine.pick_clue(0, 0)


def test_no_reveal_in_final(engine: GameEngine) -> None:
    engine.adjust_score("left", 500)
    engine.end_round()
    engine.end_round()
    assert engine.state.round == "final"
    assert engine.projection("host")["reveal"] is None
    with pytest.raises(GameError):
        engine.reveal_category()


def test_old_snapshot_loads_fully_revealed(game: Game, sched: ManualScheduler) -> None:
    e1 = GameEngine(game, sched)
    e1.set_control("left")
    e1.reveal_all_categories()
    e1.pick_clue(0, 0)
    snap = e1.snapshot()
    snap.pop("categories_revealed")  # saved before the reveal existed
    e2 = GameEngine.restore(game, ManualScheduler(), snap)
    assert e2.state.categories_revealed == NUM_CATEGORIES
    assert None not in public_titles(e2)


def test_old_untouched_snapshot_still_gets_the_reveal(game: Game, sched: ManualScheduler) -> None:
    e1 = GameEngine(game, sched)
    e1.set_control("left")  # loaded and activated before the reveal shipped, never played
    snap = e1.snapshot()
    snap.pop("categories_revealed")
    e2 = GameEngine.restore(game, ManualScheduler(), snap)
    assert e2.state.categories_revealed == 0


def test_snapshot_roundtrip_keeps_count(fresh: GameEngine, sched: ManualScheduler) -> None:
    fresh.reveal_category()
    fresh.reveal_category()
    e2 = GameEngine.restore(fresh.game, ManualScheduler(), fresh.snapshot())
    assert e2.state.categories_revealed == 2


def test_load_fresh_game_starts_hidden(engine: GameEngine) -> None:
    engine.load_game(Game())
    assert engine.state.categories_revealed == 0
