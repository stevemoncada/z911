"""Content model and scheduler basics."""

from __future__ import annotations

import asyncio

import pytest

from mad_xix.clock import AsyncioScheduler, ManualScheduler
from mad_xix.content import ContentError, Game, TiebreakerClue, clue_value, top_value
from tests.helpers import make_game


def test_values() -> None:
    assert [clue_value("single", r) for r in range(5)] == [200, 400, 600, 800, 1000]
    assert [clue_value("double", r) for r in range(5)] == [400, 800, 1200, 1600, 2000]
    assert top_value("single") == 1000 and top_value("double") == 2000


def test_blank_game_shape_and_defaults() -> None:
    g = Game()
    assert len(g.single.categories) == 6
    assert all(len(c.clues) == 5 for c in g.double.categories)
    assert g.team_name("center") == "Center"


def test_roundtrip() -> None:
    g = make_game()
    g.team_names["left"] = "Lefties"
    assert g.to_dict()["tiebreaker"] == {
        "category": "Tiebreaker category",
        "clue": "Tiebreaker clue text",
        "response": "SECRET-TB-RESPONSE",
        "note": "SECRET-TB-NOTE",
    }
    assert Game.from_dict(g.to_dict()) == g


def test_old_game_without_tiebreaker_loads_empty() -> None:
    d = make_game().to_dict()
    del d["tiebreaker"]
    g = Game.from_dict(d)
    assert g.tiebreaker == TiebreakerClue()
    assert Game.from_dict({"tiebreaker": None}).tiebreaker == TiebreakerClue()


def test_category_intro_roundtrips_and_old_json_loads_blank() -> None:
    g = make_game()
    assert g.to_dict()["single"]["categories"][3]["intro"] == "SECRET-INTRO single 3"
    assert Game.from_dict(g.to_dict()).double.categories[1].intro == "SECRET-INTRO double 1"
    d = g.to_dict()
    for rid in ("single", "double"):
        for cat in d[rid]["categories"]:
            del cat["intro"]
    old = Game.from_dict(d)
    assert all(c.intro == "" for rid in ("single", "double") for c in old.round(rid).categories)
    assert old.single.clue(0, 0).note == "SECRET-NOTE single 0/0"


def test_from_dict_pads_partial_content() -> None:
    g = Game.from_dict({"single": {"categories": [{"title": "Only", "clues": [{"clue": "x"}]}]}})
    assert g.single.categories[0].title == "Only"
    assert g.single.clue(0, 0).clue == "x"
    assert len(g.single.categories) == 6 and len(g.single.categories[0].clues) == 5


def test_from_dict_rejects_oversized_or_bad_team() -> None:
    with pytest.raises(ContentError):
        Game.from_dict({"single": {"categories": [{}] * 7}})
    with pytest.raises(ContentError):
        Game.from_dict({"double": {"categories": [{"clues": [{}] * 6}]}})
    with pytest.raises(ContentError):
        Game.from_dict({"team_names": {"middle": "x"}})


def test_validate() -> None:
    assert make_game().validate() == []
    problems = Game().validate()
    assert "single category 1: missing title" in problems
    assert "single category 1 $200: missing response" in problems
    assert not any("Daily Double" in p for p in problems)  # unflagged DDs only warn
    assert "final: missing clue" in problems
    g = make_game()
    g.single.clue(0, 0).daily_double = True
    assert "single: 2 Daily Doubles set, expected 1" in g.validate()


def test_unflagged_daily_doubles_are_only_a_warning() -> None:
    g = make_game()
    for rid in ("single", "double"):
        for cat in g.round(rid).categories:
            for c in cat.clues:
                c.daily_double = False
    assert g.validate() == []
    w = g.warnings()
    assert "single: 0 of 1 Daily Doubles set (the rest are placed randomly)" in w
    assert "double: 0 of 2 Daily Doubles set (the rest are placed randomly)" in w
    assert not any("Daily Double" in x for x in make_game().warnings())
    g.double.clue(0, 0).daily_double = True
    assert "double: 1 of 2 Daily Doubles set (the rest are placed randomly)" in g.warnings()
    # Over the allowance is still a blocking problem, not a warning.
    g.single.clue(0, 0).daily_double = True
    g.single.clue(1, 0).daily_double = True
    assert "single: 2 Daily Doubles set, expected 1" in g.validate()
    assert not any(x.startswith("single:") and "Daily Double" in x for x in g.warnings())


def test_missing_tiebreaker_is_only_a_warning() -> None:
    def missing(g: Game) -> list[str]:  # make_game's marker text trips the leak checks
        return [w for w in g.warnings() if w.startswith("tiebreaker: missing")]

    assert missing(make_game()) == []
    g = make_game()
    g.tiebreaker = TiebreakerClue()
    assert g.validate() == []  # still ready to play
    assert missing(g) == ["tiebreaker: missing (warning: only needed if Final ends in a tie)"]
    g.tiebreaker.clue = "Half done"
    assert missing(g) == [
        "tiebreaker: missing category (warning: only needed if Final ends in a tie)",
        "tiebreaker: missing response (warning: only needed if Final ends in a tie)",
    ]
    assert not any("tiebreaker" in p for p in Game().validate())


def test_manual_scheduler_order_and_cancel() -> None:
    s = ManualScheduler(start=0)
    fired: list[tuple[str, float]] = []
    s.call_later(2, lambda: fired.append(("b", s.now())))
    s.call_later(1, lambda: fired.append(("a", s.now())))
    h = s.call_later(1.5, lambda: fired.append(("x", s.now())))
    h.cancel()
    assert s.pending() == 2
    s.advance(5)
    assert fired == [("a", 1), ("b", 2)]
    assert s.now() == 5


def test_asyncio_scheduler_fires() -> None:
    async def main() -> list[str]:
        out: list[str] = []
        sched = AsyncioScheduler()
        sched.call_later(0.01, lambda: out.append("fired"))
        cancelled = sched.call_later(0.01, lambda: out.append("no"))
        cancelled.cancel()
        await asyncio.sleep(0.05)
        return out

    assert asyncio.run(main()) == ["fired"]
