"""MCP clue editor tools, called in-process through the official MCP client."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Coroutine
from typing import Any

from mcp.client.client import Client

from mad_xix.clock import ManualScheduler
from mad_xix.content import TiebreakerClue
from mad_xix.editor import build_editor
from mad_xix.store import ActiveGame, GameStore, open_active_engine
from tests.helpers import make_game

Fn = Callable[[Client, ActiveGame], Coroutine[Any, Any, None]]


def run(body: Fn) -> None:
    async def main() -> None:
        store = GameStore(":memory:")
        store.set_active_game(store.create_game("Party", make_game()))
        active = open_active_engine(store, ManualScheduler())
        async with Client(build_editor(lambda: active)) as c:
            await body(c, active)
        store.close()

    asyncio.run(asyncio.wait_for(main(), 20))


async def call(c: Client, tool: str, **args: Any) -> dict[str, Any]:
    r = await c.call_tool(tool, args)
    assert not r.is_error, r.content
    assert isinstance(r.structured_content, dict)
    return r.structured_content


async def fails(c: Client, tool: str, **args: Any) -> str:
    r = await c.call_tool(tool, args)
    assert r.is_error
    return " ".join(getattr(part, "text", "") for part in r.content)


def five(prefix: str) -> list[dict[str, Any]]:
    return [{"clue": f"{prefix} clue {i}", "response": f"{prefix} resp {i}"} for i in range(1, 6)]


def test_tool_list_and_descriptions_explain_clue_vs_response() -> None:
    async def body(c: Client, _a: ActiveGame) -> None:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert set(tools) == {
            "list_games",
            "get_game",
            "create_game",
            "copy_game",
            "set_active_game",
            "set_category",
            "set_category_intro",
            "update_clue",
            "set_daily_doubles",
            "set_final",
            "set_team_names",
            "get_theme_spec",
            "get_theme",
            "set_theme",
            "set_tiebreaker",
            "validate_game",
            "rename_game",
            "delete_game",
            "reset_game",
            "import_game",
            "list_rating_dimensions",
            "set_rating_dimension",
            "hide_rating_dimension",
            "get_clue_ratings",
            "get_taste_profile",
            "save_taste_profile",
            "get_taste_profile_history",
        }
        for name in ("set_category", "update_clue", "set_final", "set_tiebreaker", "get_game"):
            desc = tools[name].description or ""
            assert "`clue`" in desc and "`response`" in desc and "question" in desc, name

    run(body)


def test_games_create_copy_list_get_validate_and_switch() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        made = await call(c, "create_game", name="Rehearsal")
        copied = await call(c, "copy_game", source="Party", new_name="Party copy")
        games = (await call(c, "list_games"))["games"]
        assert [(g["name"], g["active"]) for g in games] == [
            ("Party", True),
            ("Rehearsal", False),
            ("Party copy", False),
        ]
        assert "already exists" in await fails(c, "create_game", name="Party")
        assert "no game named" in await fails(c, "get_game", game="Nope")

        blank = await call(c, "validate_game", game=made["game_id"])
        assert blank["ready"] is False and "single category 1: missing title" in blank["problems"]
        g = await call(c, "get_game", game="Party copy")
        assert g["id"] == copied["game_id"] and g["active"] is False
        assert g["double"][0]["clues"][4]["value"] == 2000
        assert g["single"][5]["clues"][4]["daily_double"] is True  # copied content
        assert g["tiebreaker"]["response"] == "SECRET-TB-RESPONSE"  # tiebreaker copied too
        assert g["single"][2]["intro"] == "SECRET-INTRO single 2"  # category intros copied too

        await call(c, "set_active_game", game="Rehearsal")
        assert active.game_id == made["game_id"]
        assert (await call(c, "get_game"))["id"] == made["game_id"]

    run(body)


def test_set_category_update_clue_final_teams_and_daily_doubles() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        gid = (await call(c, "create_game", name="Fresh"))["game_id"]
        out = await call(
            c, "set_category", round="double", category=6, title="Rivers", clues=five("R"), game=gid
        )
        assert out["ok"] and out["active"] is False
        await fails(c, "set_category", round="double", category=6, title="x", clues=five("R")[:4])
        await call(
            c, "update_clue", round="double", category=6, value=1200, response="Nile", game=gid
        )
        await call(
            c, "update_clue", round="double", category=6, row=1, note="say it slow", game=gid
        )
        assert "isn't a double value" in await fails(
            c, "update_clue", round="double", category=6, value=200, clue="x", game=gid
        )
        assert "not both" in await fails(
            c, "update_clue", round="single", category=1, row=1, value=200, game=gid
        )
        await call(c, "set_final", category="Space", clue="Big red", response="Mars", game=gid)
        teams = await call(c, "set_team_names", left="Sharks", right="Jets", game=gid)
        assert teams["team_names"] == {"left": "Sharks", "center": "Center", "right": "Jets"}
        teams = await call(c, "set_team_names", left=" Rays ", right="  ", game=gid)
        assert teams["team_names"] == {"left": "Rays", "center": "Center", "right": "Right"}
        assert "too long" in await fails(c, "set_team_names", center="y" * 25, game=gid)

        await call(
            c,
            "set_daily_doubles",
            round="double",
            cells=[{"category": 6, "value": 2000}, {"category": 1, "row": 2}],
            game=gid,
        )
        assert "has 1 Daily Double" in await fails(
            c,
            "set_daily_doubles",
            round="single",
            cells=[{"category": 1, "row": 1}, {"category": 2, "row": 1}],
            game=gid,
        )

        g = await call(c, "get_game", game=gid)
        rivers = g["double"][5]
        assert rivers["title"] == "Rivers"
        assert [x["clue"] for x in rivers["clues"]] == [f"R clue {i}" for i in range(1, 6)]
        assert (
            rivers["clues"][2]["response"] == "Nile" and rivers["clues"][0]["note"] == "say it slow"
        )
        assert rivers["clues"][4]["daily_double"] and g["double"][0]["clues"][1]["daily_double"]
        assert g["final"] == {
            "category": "Space",
            "clue": "Big red",
            "response": "Mars",
            "note": "",
        }
        # set_category keeps a slot's DD flag unless told otherwise
        await call(
            c,
            "set_category",
            round="double",
            category=6,
            title="Rivers 2",
            clues=five("S"),
            game=gid,
        )
        assert (await call(c, "get_game", game=gid))["double"][5]["clues"][4]["daily_double"]
        assert active.game_id != gid  # editing another game never touched the live one

    run(body)


def test_editing_the_active_game_mid_play_keeps_live_state_and_broadcasts() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        engine = active.engine
        engine.set_control("left")
        engine.reveal_all_categories()
        engine.pick_clue(0, 0)
        engine.adjust_score("center", 300)
        before = engine.snapshot()
        seen: list[int] = []
        engine.subscribe(lambda e: seen.append(e.state.seq))

        await call(c, "update_clue", round="single", category=1, row=1, clue="Fixed typo")
        assert engine.game.single.clue(0, 0).clue == "Fixed typo"
        assert engine.projection("public")["current"]["clue"] == "Fixed typo"
        after = engine.snapshot()
        assert after["phase"] == before["phase"] and after["current"] == before["current"]
        assert after["scores"] == before["scores"] and after["control"] == before["control"]
        assert after["seq"] > before["seq"] and seen  # subscribers (the hub) were told

        out = await call(c, "set_daily_doubles", round="single", cells=[{"category": 2, "row": 3}])
        assert "won't move" in out["warning"]  # single's DDs were resolved at the first pick
        assert active.store.get_game(active.game_id).single.clue(0, 0).clue == "Fixed typo"

    run(body)


def test_set_tiebreaker_get_validate_and_live_reload() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        gid = (await call(c, "create_game", name="Fresh"))["game_id"]
        fresh = await call(c, "validate_game", game=gid)
        warning = "tiebreaker: missing (warning: only needed if Final ends in a tie)"
        dd_warnings = [  # a fresh game flags no Daily Doubles: placed randomly, only a warning
            "single: 0 of 1 Daily Doubles set (the rest are placed randomly)",
            "double: 0 of 2 Daily Doubles set (the rest are placed randomly)",
        ]
        assert fresh["warnings"] == [*dd_warnings, warning]
        assert warning not in fresh["problems"]
        assert not any("Daily Double" in p for p in fresh["problems"])

        out = await call(c, "set_tiebreaker", category="Capitals", clue="Of Peru", game=gid)
        assert out["ok"] and out["active"] is False and out["warnings_remaining"] == 3
        await call(c, "set_tiebreaker", response="Lima", note="LEE-mah", game=gid)
        assert (await call(c, "get_game", game=gid))["tiebreaker"] == {
            "category": "Capitals",
            "clue": "Of Peru",
            "response": "Lima",
            "note": "LEE-mah",
        }
        assert (await call(c, "validate_game", game=gid))["warnings"] == dd_warnings

        # A game whose only gap is the tiebreaker is still ready. (make_game's marker text trips
        # the leak checks, so look at the tiebreaker-missing warnings only.)
        party = await call(c, "validate_game")
        assert party["ready"] is True and party["problems"] == []
        assert not any(w.startswith("tiebreaker: missing") for w in party["warnings"])
        blank = TiebreakerClue()
        active.store.update_game(active.game_id, lambda g: setattr(g, "tiebreaker", blank))
        party = await call(c, "validate_game")
        assert party["ready"] is True and warning in party["warnings"]

        # Editing the active game reloads the live engine.
        before = active.engine.snapshot()["seq"]
        await call(c, "set_tiebreaker", clue="Live edit")
        assert active.engine.game.tiebreaker.clue == "Live edit"
        assert active.engine.snapshot()["seq"] > before

    run(body)


def test_category_intro_set_keep_clear_and_live_reload() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        gid = (await call(c, "create_game", name="Fresh"))["game_id"]
        await call(
            c,
            "set_category",
            round="single",
            category=2,
            title="Words",
            clues=five("W"),
            intro="  Each response is one word.  ",
            game=gid,
        )
        g = await call(c, "get_game", game=gid)
        assert g["single"][1]["intro"] == "Each response is one word."
        assert g["single"][0]["intro"] == ""

        # set_category without intro keeps the current one.
        await call(
            c, "set_category", round="single", category=2, title="W2", clues=five("X"), game=gid
        )
        g = await call(c, "get_game", game=gid)
        assert g["single"][1]["title"] == "W2"
        assert g["single"][1]["intro"] == "Each response is one word."

        # set_category_intro sets only the intro; blank clears it.
        out = await call(
            c, "set_category_intro", round="double", category=6, intro="Rhymes", game=gid
        )
        assert out["ok"] and out["round"] == "double" and out["category"] == 6
        g = await call(c, "get_game", game=gid)
        assert g["double"][5]["intro"] == "Rhymes" and g["double"][5]["title"] == ""
        await call(c, "set_category_intro", round="single", category=2, intro="", game=gid)
        g = await call(c, "get_game", game=gid)
        assert g["single"][1]["intro"] == ""
        assert g["single"][1]["clues"][0]["clue"] == "X clue 1"  # clues untouched
        await fails(c, "set_category_intro", round="single", category=7, intro="x", game=gid)

        # Copy carries intros; editing the active game reloads the live engine.
        await call(c, "set_category_intro", round="double", category=6, intro="Rhymes", game=gid)
        await call(c, "copy_game", source=gid, new_name="Fresh copy")
        assert (await call(c, "get_game", game="Fresh copy"))["double"][5]["intro"] == "Rhymes"
        before = active.engine.snapshot()["seq"]
        await call(c, "set_category_intro", round="single", category=1, intro="Live intro")
        assert active.engine.game.single.categories[0].intro == "Live intro"
        assert active.engine.snapshot()["seq"] > before

    run(body)


def test_descriptions_no_longer_tie_the_intro_to_row1_notes() -> None:
    async def body(c: Client, _a: ActiveGame) -> None:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        text = " ".join((t.description or "") + str(t.input_schema) for t in tools.values()).lower()
        assert "row 1 it is" not in text and "row-1" not in text
        assert "intro" in (tools["set_category_intro"].description or "")
        assert "intro" in str(tools["set_category"].input_schema)

    run(body)


def test_get_theme_spec_lists_all_slots() -> None:
    from mad_xix.theme import THEME_SLOTS

    async def body(c: Client, _a: ActiveGame) -> None:
        spec = await call(c, "get_theme_spec")
        assert [s["name"] for s in spec["slots"]] == list(THEME_SLOTS)
        assert all({"name", "default", "paints"} == set(s) for s in spec["slots"])

    run(body)


def test_set_theme_active_game_broadcasts_and_keeps_live_state() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        active.engine.adjust_score("left", 400)
        seq = active.engine.state.seq
        out = await call(c, "set_theme", colors={"accent": "#C8102E"})
        assert out["ok"] and out["theme"] == {"accent": "#c8102e"}
        assert active.engine.state.scores["left"] == 400
        assert active.engine.state.seq > seq
        assert active.engine.projection("public")["theme"] == {"accent": "#c8102e"}
        got = await call(c, "get_theme")
        assert got["theme"] == {"accent": "#c8102e"}
        assert got["palette"]["accent"] == "#c8102e" and got["palette"]["board"] == "#060ce9"

    run(body)


def test_set_theme_blank_and_reset() -> None:
    async def body(c: Client, _a: ActiveGame) -> None:
        await call(c, "set_theme", colors={"accent": "#111111", "board": "#222222"})
        out = await call(c, "set_theme", colors={"accent": ""})
        assert out["theme"] == {"board": "#222222"}
        out = await call(c, "set_theme", colors={"text": "#333333"}, reset=True)
        assert out["theme"] == {"text": "#333333"}
        out = await call(c, "set_theme", reset=True)
        assert out["theme"] == {}

    run(body)


def test_set_theme_rejects_bad_hex() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        await call(c, "set_theme", colors={"board": "#222222"})
        assert "#rrggbb" in await fails(c, "set_theme", colors={"accent": "red"})
        assert "unknown theme slot" in await fails(c, "set_theme", colors={"nope": "#111111"})
        assert (await call(c, "get_theme"))["theme"] == {"board": "#222222"}

    run(body)


def test_get_game_and_copy_game_include_theme() -> None:
    async def body(c: Client, _a: ActiveGame) -> None:
        await call(c, "set_theme", colors={"accent": "#c8102e"})
        assert (await call(c, "get_game"))["theme"] == {"accent": "#c8102e"}
        await call(c, "copy_game", source="Party", new_name="Copy")
        assert (await call(c, "get_theme", game="Copy"))["theme"] == {"accent": "#c8102e"}

    run(body)


def test_set_final_note_roundtrips_and_is_host_only() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        assert (await call(c, "get_game"))["final"]["note"] == "SECRET-FN-NOTE"
        await call(c, "set_final", response="Mars")  # only passed fields change
        assert (await call(c, "get_game"))["final"]["note"] == "SECRET-FN-NOTE"
        await call(c, "set_final", note="say 'Mahrs'")
        g = await call(c, "get_game")
        assert g["final"]["note"] == "say 'Mahrs'" and g["final"]["response"] == "Mars"
        assert active.engine.projection("host")  # live reload ran
        await call(c, "set_final", note="")
        assert (await call(c, "get_game"))["final"]["note"] == ""

    run(body)


def test_set_category_note_keep_clear_and_clear_on_new_response() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        clues = [
            {"clue": f"c{i}", "response": f"Resp {i}", "note": f"note {i}"} for i in range(1, 6)
        ]
        await call(c, "set_category", round="single", category=1, title="T", clues=clues)
        again = [
            {"clue": "new 1", "response": "  resp   1 "},  # same response: keeps the note
            {"clue": "new 2", "response": "Different"},  # changed: note cleared
            {"clue": "new 3", "response": "Resp 3", "note": ""},  # empty string clears
            {"clue": "new 4", "response": "Other", "note": "fresh"},  # explicit note wins
            {"clue": "new 5", "response": "Resp 5"},
        ]
        await call(c, "set_category", round="single", category=1, title="T", clues=again)
        got = (await call(c, "get_game"))["single"][0]["clues"]
        assert [x["note"] for x in got] == ["note 1", "", "", "fresh", "note 5"]

    run(body)


def test_daily_double_cap_refused_with_nothing_saved() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        # make_game: single has 1 DD at category 6 row 5 ($1,000)
        flagged = five("D")
        flagged[1]["daily_double"] = True
        err = await fails(c, "set_category", round="single", category=2, title="X", clues=flagged)
        assert "single allows 1 Daily Double" in err
        assert "category 6 row 5 ($1000)" in err and "set_daily_doubles" in err
        g = await call(c, "get_game")
        assert g["single"][1]["title"] == "single cat 1"  # unchanged: nothing saved
        assert not g["single"][1]["clues"][1]["daily_double"]

        err = await fails(c, "update_clue", round="single", category=1, row=1, daily_double=True)
        assert "single allows 1 Daily Double" in err
        # Moving it is fine: clear first, then flag; double has room for 2 (has 2: refuses a 3rd)
        await call(c, "update_clue", round="single", category=6, row=5, daily_double=False)
        await call(c, "update_clue", round="single", category=1, row=1, daily_double=True)
        assert "double allows 2 Daily Doubles" in await fails(
            c, "update_clue", round="double", category=2, row=2, daily_double=True
        )
        # Omitting the flag never trips the cap
        await call(c, "set_category", round="double", category=1, title="Y", clues=five("E"))

    run(body)


def test_all_digit_game_names_rejected_for_new_games() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        for name in ("2024", " 7 "):
            assert "all digits" in await fails(c, "create_game", name=name)
            assert "all digits" in await fails(c, "copy_game", source="Party", new_name=name)
        for name in ("   ", " \t"):
            assert "blank" in await fails(c, "create_game", name=name)
            assert "blank" in await fails(c, "copy_game", source="Party", new_name=name)
            assert "blank" in await fails(c, "rename_game", game="Party", new_name=name)
            assert "give a name" in await fails(
                c, "import_game", game=await call(c, "get_game"), name=name
            )
        await call(c, "create_game", name="2024 party")
        # an existing digit-named game still resolves by name/id
        gid = active.store.create_game("99")
        assert (await call(c, "get_game", game=gid))["name"] == "99"

    run(body)


def test_tool_descriptions_mention_theme_copy_and_dd_locking() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        tools = {t.name: t.description or "" for t in (await c.list_tools()).tools}
        assert "theme" in tools["copy_game"]
        dd = tools["set_daily_doubles"]
        assert "first pick" in dd and "locked" in dd
        assert "note" in tools["set_final"]

    run(body)


def test_rename_game_keeps_progress_and_checks_names() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        active.engine.adjust_score("left", 400)
        out = await call(c, "rename_game", game="Party", new_name="  Night  ")
        assert out["name"] == "Night" and out["active"] is True
        assert active.store.game_id_by_name("Night") == active.game_id
        assert active.engine.state.scores["left"] == 400
        assert active.store.load_live_state(active.game_id) is not None
        other = await call(c, "create_game", name="Other")
        assert "already exists" in await fails(c, "rename_game", game="Night", new_name="Other")
        assert "all digits" in await fails(c, "rename_game", game=other["game_id"], new_name="42")
        assert "no game named" in await fails(c, "rename_game", game="Nope", new_name="X")

    run(body)


def test_delete_game_needs_exact_name_and_refuses_active() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        gid = (await call(c, "copy_game", source="Party", new_name="Scratch"))["game_id"]
        active.store.save_live_state(gid, {"x": 1})
        assert "exact name" in await fails(c, "delete_game", game="Scratch", confirm_name="scratch")
        assert "active" in await fails(c, "delete_game", game="Party", confirm_name="Party")
        assert len((await call(c, "list_games"))["games"]) == 2
        out = await call(c, "delete_game", game="Scratch", confirm_name="Scratch")
        assert out["deleted_id"] == gid and out["deleted_name"] == "Scratch"
        assert [g["name"] for g in (await call(c, "list_games"))["games"]] == ["Party"]
        assert active.store.load_live_state(gid) is None

    run(body)


def test_reset_game_clears_progress_keeps_clues() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        active.engine.adjust_score("left", 400)
        assert "exact name" in await fails(c, "reset_game", game="Party", confirm_name="party")
        assert active.engine.state.scores["left"] == 400
        out = await call(c, "reset_game", game="Party", confirm_name="Party")
        assert out["active"] is True and active.engine.state.scores["left"] == 0
        assert (await call(c, "get_game"))["single"][0]["clues"][0]["clue"]
        # a non-active game: saved progress is dropped, clues stay
        gid = (await call(c, "copy_game", source="Party", new_name="Side"))["game_id"]
        active.store.save_live_state(gid, {"x": 1})
        await call(c, "reset_game", game=gid, confirm_name="Side")
        assert active.store.load_live_state(gid) is None
        assert active.engine.state.scores["left"] == 0
        assert (await call(c, "get_game", game=gid))["single"][0]["clues"][0]["clue"]

    run(body)


def _content(g: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in g.items() if k not in ("id", "name", "active")}


def test_import_game_round_trips_and_never_activates() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        await call(c, "set_theme", colors={"board": "#112233"})
        await call(c, "set_team_names", left="Sharks")
        src = await call(c, "get_game")
        out = await call(c, "import_game", game=src, name="Imported")
        assert out["ok"] and out["name"] == "Imported"
        assert isinstance(out["ready"], bool) and isinstance(out["warnings"], list)
        back = await call(c, "get_game", game=out["game_id"])
        assert back["active"] is False and active.game_id != out["game_id"]
        assert _content(back) == _content(src)
        assert back["theme"] == {"board": "#112233"} and back["team_names"]["left"] == "Sharks"
        # name from the object; existing names are never overwritten
        assert "already exists" in await fails(c, "import_game", game=src)
        again = await call(c, "validate_game", game=out["game_id"])
        assert again["problems"] == out["problems"] and again["warnings"] == out["warnings"]

    run(body)


def test_import_game_is_strict_and_all_or_nothing() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        src = await call(c, "get_game")
        before = len((await call(c, "list_games"))["games"])

        def drop_cat(g: dict[str, Any]) -> None:
            g["single"].pop()

        def drop_clue(g: dict[str, Any]) -> None:
            g["double"][2]["clues"].pop()

        def wrong_value(g: dict[str, Any]) -> None:
            g["single"][0]["clues"][1]["value"] = 999

        def wrong_row(g: dict[str, Any]) -> None:
            g["single"][0]["clues"][1]["row"] = 4

        def extra_top(g: dict[str, Any]) -> None:
            g["bogus"] = 1

        def extra_clue(g: dict[str, Any]) -> None:
            g["single"][1]["clues"][0]["extra"] = 1

        def extra_final(g: dict[str, Any]) -> None:
            g["final"]["extra"] = 1

        def not_str(g: dict[str, Any]) -> None:
            g["single"][1]["clues"][0]["clue"] = 5

        def bad_theme(g: dict[str, Any]) -> None:
            g["theme"] = {"nope": "#000000"}

        def long_team(g: dict[str, Any]) -> None:
            g["team_names"]["left"] = "y" * 30

        def two_dd(g: dict[str, Any]) -> None:
            g["single"][0]["clues"][0]["daily_double"] = True
            g["single"][1]["clues"][0]["daily_double"] = True

        cases = [
            (drop_cat, "exactly 6 categories"),
            (drop_clue, "exactly 5 clues"),
            (wrong_value, "value must be"),
            (wrong_row, "row must be"),
            (extra_top, "unknown key"),
            (extra_clue, "unknown key"),
            (extra_final, "unknown key"),
            (not_str, "must be a string"),
            (bad_theme, "unknown theme slot"),
            (long_team, "too long"),
            (two_dd, "allows 1 Daily Double"),
        ]
        for mutate, expect in cases:
            g = copy.deepcopy(src)
            mutate(g)
            msg = await fails(c, "import_game", game=g, name="Broken")
            assert expect in msg, (expect, msg)
        assert "all digits" in await fails(c, "import_game", game=src, name="123")

        def bool_row(g: dict[str, Any]) -> None:
            g["single"][0]["clues"][0]["row"] = True

        def float_value(g: dict[str, Any]) -> None:
            g["single"][0]["clues"][0]["value"] = 200.0

        def bool_category(g: dict[str, Any]) -> None:
            g["single"][0]["category"] = True

        for mutate, expect in [
            (bool_row, "row must be"),
            (float_value, "value must be"),
            (bool_category, "category number must be"),
        ]:
            g = copy.deepcopy(src)
            mutate(g)
            assert expect in await fails(c, "import_game", game=g, name="Strict")
        assert "give a name" in await fails(c, "import_game", game={**src, "name": " "})
        assert len((await call(c, "list_games"))["games"]) == before

    run(body)


# ---- clue ratings + taste profile (Z91-1062) ---------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 1_700_000_000.0

    def __call__(self) -> float:
        self.t += 1.0
        return self.t


def run_ratings(body: Fn) -> None:
    async def main() -> None:
        store = GameStore(":memory:", clock=_Clock())
        store.set_active_game(store.create_game("Party", make_game()))
        active = open_active_engine(store, ManualScheduler())
        async with Client(build_editor(lambda: active)) as c:
            await body(c, active)
        store.close()

    asyncio.run(asyncio.wait_for(main(), 20))


def _rate(
    active: ActiveGame,
    *,
    cat: int,
    row: int = 0,
    scores: dict[str, int],
    note: str = "",
    run_id: int | None = None,
    game_id: int | None = None,
) -> Any:
    return active.store.save_clue_rating(
        user_id=f"user{cat}",  # global: every user's ratings come back
        run_id=run_id,
        game_id=game_id,
        round="single",
        cat=cat,
        row=row,
        snapshot={
            "game_name": "Party",
            "category_title": f"Cat {cat}",
            "value": 200 * (row + 1),
            "clue": f"Clue {cat}",
            "response": f"Resp {cat}",
        },
        outcome="right",
        buzz_ms=900,
        scores=scores,
        note=note,
    )


def test_rating_tools_listed_with_scale_in_descriptions() -> None:
    async def body(c: Client, _a: ActiveGame) -> None:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        for name in (
            "list_rating_dimensions",
            "set_rating_dimension",
            "get_clue_ratings",
            "get_taste_profile",
        ):
            desc = tools[name].description or ""
            assert "-3..+3" in desc and "0 never appears" in desc, name
            assert "relative to the clue's dollar value" in desc, name
        assert "get his OK" in (tools["save_taste_profile"].description or "")
        assert {"hide_rating_dimension", "get_taste_profile_history"} <= set(tools)

    run(body)


def test_dimensions_list_create_update_hide_and_show_again() -> None:
    async def body(c: Client, _a: ActiveGame) -> None:
        dims = (await call(c, "list_rating_dimensions"))["dimensions"]
        assert [d["key"] for d in dims] == [
            "difficulty",
            "obscurity",
            "category_fit",
            "fairness",
            "fun",
        ]
        assert dims[0]["relative_to_value"] is True and dims[0]["hidden"] is False

        new = await call(
            c, "set_rating_dimension", key="wordplay", low_label="flat", high_label="clever"
        )
        assert new["dimension"]["label"] == "Wordplay" and new["dimension"]["position"] == 5
        assert "low_label" in await fails(c, "set_rating_dimension", key="other", label="X")
        assert "slug" in await fails(c, "set_rating_dimension", key="Bad Key", low_label="a")

        upd = await call(c, "set_rating_dimension", key="fun", high_label="adored")
        assert upd["dimension"]["high_label"] == "adored" and upd["dimension"]["low_label"] == "meh"

        await call(c, "hide_rating_dimension", key="fun")
        assert "fun" not in [
            d["key"] for d in (await call(c, "list_rating_dimensions"))["dimensions"]
        ]
        shown = await call(c, "list_rating_dimensions", include_hidden=True)
        assert next(d for d in shown["dimensions"] if d["key"] == "fun")["hidden"] is True
        assert "no rating dimension" in await fails(c, "hide_rating_dimension", key="nope")

        again = await call(c, "set_rating_dimension", key="fun")
        assert again["dimension"]["hidden"] is False

    run(body)


def test_get_clue_ratings_filters_paging_summary_and_hidden_labels() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        gid = active.game_id
        other = active.store.create_game("Other", make_game())
        _rate(active, cat=0, scores={"fun": 3, "difficulty": -2}, game_id=gid)
        _rate(active, cat=1, scores={"fun": -3}, note="  groan  ", game_id=gid)
        _rate(active, cat=2, scores={"fairness": 1}, game_id=other)
        _rate(active, cat=3, scores={"fun": 1}, note="ok")

        first = await call(c, "get_clue_ratings", limit=3)
        assert [i["snapshot"]["clue"] for i in first["items"]] == ["Clue 3", "Clue 2", "Clue 1"]
        assert first["next_cursor"]
        item = first["items"][2]
        assert item["category"] == 2 and item["row"] == 1 and item["note"] == "groan"
        assert item["outcome"] == "right" and item["buzz_ms"] == 900
        assert item["scores"] == {"Fun": -3}

        summ = first["summary"]
        assert summ["count"] == 4 and summ["with_note"] == 2
        fun = summ["dimensions"]["Fun"]
        assert fun["rated"] == 3 and fun["average"] == 0.33
        assert [x["clue"] for x in fun["highest"]] == ["Clue 0", "Clue 3"]
        assert [x["score"] for x in fun["lowest"]] == [-3]
        assert list(summ["dimensions"]) == ["Difficulty", "Fairness", "Fun"]  # display order

        rest = await call(c, "get_clue_ratings", limit=3, cursor=first["next_cursor"])
        assert [i["snapshot"]["clue"] for i in rest["items"]] == ["Clue 0"]
        assert rest["next_cursor"] is None and "summary" not in rest

        by_game = await call(c, "get_clue_ratings", game="Other")
        assert [i["snapshot"]["clue"] for i in by_game["items"]] == ["Clue 2"]
        noted = await call(c, "get_clue_ratings", has_note=True)
        assert {i["snapshot"]["clue"] for i in noted["items"]} == {"Clue 1", "Clue 3"}
        loved = await call(c, "get_clue_ratings", dimension="Fun", min=1)
        assert [i["snapshot"]["clue"] for i in loved["items"]] == ["Clue 3", "Clue 0"]
        assert loved["summary"]["count"] == 2
        hated = await call(c, "get_clue_ratings", dimension="fun", max=-1)
        assert [i["snapshot"]["clue"] for i in hated["items"]] == ["Clue 1"]
        assert "unknown rating dimension" in await fails(c, "get_clue_ratings", dimension="zzz")
        assert "need a dimension" in await fails(c, "get_clue_ratings", min=1)
        assert "bad cursor" in await fails(c, "get_clue_ratings", cursor="garbage")
        await fails(c, "get_clue_ratings", dimension="fun", min=4)

        active.store.hide_rating_dimension("fun")
        hid = await call(c, "get_clue_ratings", dimension="fun")
        assert hid["items"][0]["scores"] == {"Fun (hidden)": 1}
        assert "Fun (hidden)" in hid["summary"]["dimensions"]

    run_ratings(body)


def test_since_last_refresh_and_taste_profile_versions() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        empty = await call(c, "get_taste_profile")
        assert empty == {
            "body": "",
            "version": None,
            "refreshed_through": None,
            "created_at": None,
            "ratings_since_refresh": 0,
        }
        a = _rate(active, cat=0, scores={"fun": 2})
        _rate(active, cat=1, scores={"fun": -1})
        assert (await call(c, "get_taste_profile"))["ratings_since_refresh"] == 2
        everything = await call(c, "get_clue_ratings", since="last_refresh")
        assert len(everything["items"]) == 2 and everything["since"] is None

        newest = everything["items"][0]["updated_at"]
        v1 = await call(c, "save_taste_profile", body="# v1", refreshed_through=newest)
        assert v1["ok"] and v1["version"] == 1 and v1["refreshed_through"] == newest
        prof = await call(c, "get_taste_profile")
        assert prof["body"] == "# v1" and prof["ratings_since_refresh"] == 0
        assert (await call(c, "get_clue_ratings", since="last_refresh"))["items"] == []

        _rate(active, cat=2, scores={"fairness": 3})
        _rate(active, cat=0, scores={"fun": 3}, run_id=None)  # a new row (no run): counts too
        assert a is not None
        assert (await call(c, "get_taste_profile"))["ratings_since_refresh"] == 2
        fresh = await call(c, "get_clue_ratings", since="last_refresh")
        assert [i["snapshot"]["clue"] for i in fresh["items"]] == ["Clue 0", "Clue 2"]
        assert fresh["summary"]["count"] == 2
        assert len((await call(c, "get_clue_ratings", since=0))["items"]) == 4
        assert "epoch seconds" in await fails(c, "get_clue_ratings", since="yesterday")

        await call(c, "save_taste_profile", body="# v2", refreshed_through=None)
        await call(c, "save_taste_profile", body="# v1", refreshed_through=newest)  # roll back
        hist = (await call(c, "get_taste_profile_history", limit=2))["versions"]
        assert [(p["version"], p["body"]) for p in hist] == [(3, "# v1"), (2, "# v2")]
        assert len((await call(c, "get_taste_profile_history"))["versions"]) == 3
        assert "KB" in await fails(
            c, "save_taste_profile", body="x" * (40 * 1024 + 1), refreshed_through=None
        )
        assert (await call(c, "get_taste_profile"))["version"] == 3

    run_ratings(body)
