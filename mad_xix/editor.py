"""The MCP clue editor: tools Claude (Desktop or Code) uses to author games.

Mounted by ``mad_xix.server`` at ``/mcp`` (Streamable HTTP, stateless, JSON responses) behind
``mad_xix.auth.McpAuth``. Every tool runs on the event loop, so edits to the active game go
straight through ``ActiveGame.reload_content()`` -> ``engine.set_content`` (live state untouched,
``seq`` bumped) and the hub broadcasts the new projection.

Numbering is human: categories 1-6 left to right, rows 1-5 top ($200/$400) to bottom; a clue can
also be addressed by its dollar value instead of its row.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from .content import (
    DAILY_DOUBLE_COUNT,
    MAX_TEAM_NAME_LEN,
    NUM_CATEGORIES,
    NUM_ROWS,
    TEAMS,
    ContentError,
    FinalClue,
    Game,
    RoundId,
    TiebreakerClue,
    apply_team_names,
    clue_value,
)
from .store import ActiveGame, StoreError
from .theme import (
    THEME_SLOTS,
    apply_theme,
    effective_palette,
    expand_theme,
    normalize_theme,
)

INTRO_TERM = (
    "A category's optional `intro` is a line the host reads aloud when that category's title is "
    "revealed at the start of the round (e.g. 'each response is one word'); it is shown only on "
    "the host phone, but it is read out, so it must not give away any responses."
)

TERMS = (
    "Terminology: a `clue` is the text shown on the board and read aloud (the show calls it the "
    "'answer'; most people casually call it the 'question'). A `response` is what players must "
    "say to be right (the show's 'question', casually the 'answer'). If the user says "
    "'question/answer' loosely, the thing read out is the `clue` and the thing players reply is "
    "the `response`; phrasing the response as 'What is ...?' is optional. `note` is a private "
    "host-only aside (pronunciation, acceptable alternates); the Final clue has one too. "
    + INTRO_TERM
    + " Responses and notes are never shown to players before the reveal (a Final note never "
    "reaches the TV or phones)."
)

INSTRUCTIONS = (
    "Clue editor for MAD XIX, a Jeopardy-style party game. A game has two rounds, 'single' "
    "($200-$1,000) and 'double' ($400-$2,000), each 6 categories x 5 clues, plus one Final "
    "clue and an optional tiebreaker clue (played only if Final ends with a tie for first; set "
    "it with set_tiebreaker). Categories are numbered 1-6 left to right; rows 1-5 top "
    "(cheapest) to bottom; values "
    "are derived from the row. Daily Doubles: 1 in single, 2 in double (unset ones are placed "
    "randomly). Tools default to the active game (the one being played) when `game` is omitted; "
    "editing it mid-game is safe and only changes the text. " + TERMS
)

RoundArg = Annotated[
    Literal["single", "double"],
    Field(
        description="'single' (Jeopardy, $200-$1,000) or 'double' (Double Jeopardy, $400-$2,000)"
    ),
]
CategoryArg = Annotated[int, Field(ge=1, le=NUM_CATEGORIES, description="Category column, 1-6")]
GameArg = Annotated[
    int | str | None,
    Field(description="Game id or exact name. Omit for the active game (the one being played)."),
]
IntroArg = Annotated[
    str | None,
    Field(
        description="Optional line the host reads aloud when this category's title is revealed "
        "(host phone only; no response hints). Omit to keep the current intro; blank clears it."
    ),
]


class ClueIn(BaseModel):
    clue: str = Field(
        description="Text shown and read aloud (casually: the 'question'; the show's 'answer')."
    )
    response: str = Field(
        description="What players must say (casually: the 'answer'; the show's 'question')."
    )
    note: str | None = Field(
        None,
        description=(
            "Optional host-only note (pronunciation, acceptable alternates). Never shown "
            "to players. Omit to keep the slot's current note (cleared if the response changed, "
            "since the note belonged to the old response); an empty string clears it."
        ),
    )
    daily_double: bool | None = Field(
        None, description="Mark as a Daily Double. Omit to leave the current flag unchanged."
    )


class CellIn(BaseModel):
    category: int = Field(ge=1, le=NUM_CATEGORIES, description="Category column, 1-6")
    row: int | None = Field(None, ge=1, le=NUM_ROWS, description="Row 1-5 (top to bottom)")
    value: int | None = Field(None, description="Dollar value instead of row, e.g. 800")


def _row(round_id: RoundId, row: int | None, value: int | None) -> int:
    """0-based row from a 1-based ``row`` or a dollar ``value`` (exactly one)."""
    if (row is None) == (value is None):
        raise ToolError("give either row (1-5) or value (dollars), not both")
    if row is not None:
        if not 1 <= row <= NUM_ROWS:
            raise ToolError("row must be 1-5")
        return row - 1
    for r in range(NUM_ROWS):
        if clue_value(round_id, r) == value:
            return r
    allowed = ", ".join(f"${clue_value(round_id, r)}" for r in range(NUM_ROWS))
    raise ToolError(f"${value} isn't a {round_id} value; use one of {allowed}")


def _same_response(a: str, b: str) -> bool:
    """Equal ignoring case and runs of whitespace (a note stays with an unchanged response)."""
    return " ".join(a.split()).casefold() == " ".join(b.split()).casefold()


def _check_daily_doubles(g: Game, round_id: RoundId, mine: set[tuple[int, int]]) -> None:
    """Refuse a Daily Double flag that takes the round past its allowance (``mine`` = the cells
    this edit just flagged). Raising inside the edit means nothing is saved."""
    want = DAILY_DOUBLE_COUNT[round_id]
    flagged = g.round(round_id).daily_double_cells()
    if not mine or len(flagged) <= want:
        return
    others = ", ".join(
        f"category {ci + 1} row {ri + 1} (${clue_value(round_id, ri)})"
        for ci, ri in flagged
        if (ci, ri) not in mine
    )
    raise ToolError(
        f"{round_id} allows {want} Daily Double{'s' if want != 1 else ''}; already flagged: "
        f"{others or 'none besides this edit'}. Clear one first "
        "(daily_double: false, or set_daily_doubles)"
    )


def game_dict(game: Game) -> dict[str, Any]:
    """Full board, 1-based, with values — what ``get_game`` returns."""

    def round_dict(rid: RoundId) -> list[dict[str, Any]]:
        return [
            {
                "category": ci + 1,
                "title": cat.title,
                "intro": cat.intro,
                "clues": [
                    {
                        "row": ri + 1,
                        "value": clue_value(rid, ri),
                        "clue": c.clue,
                        "response": c.response,
                        "note": c.note,
                        "daily_double": c.daily_double,
                    }
                    for ri, c in enumerate(cat.clues)
                ],
            }
            for ci, cat in enumerate(game.round(rid).categories)
        ]

    return {
        "team_names": {t: game.team_name(t) for t in TEAMS},
        "theme": dict(game.theme),
        "single": round_dict("single"),
        "double": round_dict("double"),
        "final": game.final.to_dict(),
        "tiebreaker": game.tiebreaker.to_dict(),
    }


_IMPORT_TOP = {
    "id",
    "active",
    "name",
    "team_names",
    "theme",
    "single",
    "double",
    "final",
    "tiebreaker",
}
_IMPORT_CLUE = {"row", "value", "clue", "response", "note", "daily_double"}
_IMPORT_CATEGORY = {"category", "title", "intro", "clues"}
_IMPORT_FINAL = {"category", "clue", "response", "note"}


def _obj(value: object, where: str, allowed: set[str]) -> dict[str, Any]:
    """``value`` as an object whose keys are all in ``allowed`` (else a ToolError)."""
    if not isinstance(value, dict):
        raise ToolError(f"{where}: must be an object")
    extra = sorted(str(k) for k in value if k not in allowed)
    if extra:
        raise ToolError(f"{where}: unknown key(s) {', '.join(extra)}")
    return value


def _text(d: dict[str, Any], key: str, where: str) -> str:
    v = d.get(key, "")
    if not isinstance(v, str):
        raise ToolError(f"{where}: {key} must be a string")
    return v


def _import_final(value: object, where: str, cls: type[FinalClue] | type[TiebreakerClue]) -> Any:
    d = _obj(value, where, _IMPORT_FINAL)
    return cls(**{k: _text(d, k, where) for k in sorted(_IMPORT_FINAL)})


def _is_int(v: Any) -> bool:
    """A real integer (not a bool, not 200.0)."""
    return type(v) is int


def game_from_import(data: dict[str, Any]) -> Game:
    """Build a ``Game`` from a ``get_game``-shaped object, strictly (anything off is a
    ToolError naming the spot, and nothing is built)."""
    _obj(data, "game", _IMPORT_TOP)
    game = Game()
    for rid in ("single", "double"):
        cats = data.get(rid)
        if not isinstance(cats, list) or len(cats) != NUM_CATEGORIES:
            raise ToolError(f"{rid}: must be a list of exactly {NUM_CATEGORIES} categories")
        for ci, raw in enumerate(cats):
            where = f"{rid} category {ci + 1}"
            cd = _obj(raw, where, _IMPORT_CATEGORY)
            if not _is_int(cd.get("category", ci + 1)) or cd.get("category", ci + 1) != ci + 1:
                raise ToolError(f"{where}: category number must be {ci + 1} (in order)")
            clues = cd.get("clues")
            if not isinstance(clues, list) or len(clues) != NUM_ROWS:
                raise ToolError(f"{where}: must have exactly {NUM_ROWS} clues")
            cat = game.round(rid).categories[ci]
            cat.title = _text(cd, "title", where)
            cat.intro = _text(cd, "intro", where)
            for ri, rawc in enumerate(clues):
                at = f"{where} row {ri + 1}"
                c = _obj(rawc, at, _IMPORT_CLUE)
                if not _is_int(c.get("row", ri + 1)) or c.get("row", ri + 1) != ri + 1:
                    raise ToolError(f"{at}: row must be {ri + 1} (in order)")
                value = c.get("value", clue_value(rid, ri))
                if not _is_int(value) or value != clue_value(rid, ri):
                    raise ToolError(f"{at}: value must be {clue_value(rid, ri)}")
                dd = c.get("daily_double", False)
                if not isinstance(dd, bool):
                    raise ToolError(f"{at}: daily_double must be true or false")
                slot = cat.clues[ri]
                slot.clue = _text(c, "clue", at)
                slot.response = _text(c, "response", at)
                slot.note = _text(c, "note", at)
                slot.daily_double = dd
        flagged = game.round(rid).daily_double_cells()
        if len(flagged) > DAILY_DOUBLE_COUNT[rid]:
            where = ", ".join(
                f"category {ci + 1} row {ri + 1} (${clue_value(rid, ri)})" for ci, ri in flagged
            )
            raise ToolError(
                f"{rid} allows {DAILY_DOUBLE_COUNT[rid]} Daily Double(s); the import flags "
                f"{len(flagged)}: {where}"
            )
    game.final = _import_final(data.get("final", {}), "final", FinalClue)
    game.tiebreaker = _import_final(data.get("tiebreaker", {}), "tiebreaker", TiebreakerClue)
    try:
        apply_team_names(game, data.get("team_names", {}))
        game.theme = {k: v for k, v in normalize_theme(data.get("theme", {})).items() if v}
    except ContentError as e:
        raise ToolError(str(e)) from e
    return game


def build_editor(get_active: Callable[[], ActiveGame]) -> MCPServer:
    """The MCP server with all clue-editing tools; ``get_active`` resolves at call time."""
    mcp: MCPServer = MCPServer("mad-xix", title="MAD XIX clue editor", instructions=INSTRUCTIONS)

    def resolve(game: int | str | None) -> int:
        active = get_active()
        if game is None or game == "":
            return active.game_id
        if isinstance(game, int) or (isinstance(game, str) and game.isdigit()):
            gid = int(game)
            if any(g.id == gid for g in active.store.list_games()):
                return gid
            if isinstance(game, int):
                raise ToolError(f"no game with id {gid}")
        try:
            return active.store.game_id_by_name(str(game))
        except StoreError as e:
            names = ", ".join(repr(g.name) for g in active.store.list_games())
            raise ToolError(f"{e}; games: {names}") from e

    def new_name_ok(name: str) -> str:
        """A trimmed new game name; all digits would be mistaken for a game id."""
        name = name.strip()
        if not name:
            raise ToolError("game name can't be blank")
        if name.isdigit():
            raise ToolError("game names can't be all digits (they'd look like a game id)")
        return name

    def edit(game: int | str | None, fn: Callable[[Game], None]) -> tuple[int, Game, bool]:
        """Read-modify-write; refresh the live engine if this is the active game."""
        active = get_active()
        gid = resolve(game)
        try:
            saved = active.store.update_game(gid, fn)
        except (StoreError, ContentError) as e:
            raise ToolError(str(e)) from e
        is_active = gid == active.game_id
        if is_active:
            active.reload_content()
        return gid, saved, is_active

    def summary(gid: int, game: Game, is_active: bool, **extra: Any) -> dict[str, Any]:
        problems = game.validate()
        return {"ok": True, "game_id": gid, "active": is_active, **extra} | {
            "problems_remaining": len(problems),
            "warnings_remaining": len(game.warnings()),
        }

    @mcp.tool(description="List all games (id, name, which one is active, last edit time).")
    async def list_games() -> dict[str, Any]:
        games = get_active().store.list_games()
        return {
            "games": [
                {"id": g.id, "name": g.name, "active": g.active, "updated_at": g.updated_at}
                for g in games
            ]
        }

    @mcp.tool(
        description="The full board of a game: team names, both rounds (category titles, intros "
        "and every clue with its row, dollar value, clue, response, note, Daily Double flag), the "
        "Final and the tiebreaker. " + TERMS
    )
    async def get_game(game: GameArg = None) -> dict[str, Any]:
        active = get_active()
        gid = resolve(game)
        name = next(g.name for g in active.store.list_games() if g.id == gid)
        return {"id": gid, "name": name, "active": gid == active.game_id} | game_dict(
            active.store.get_game(gid)
        )

    @mcp.tool(
        description="Create a new, empty game with this name (it does not become active). "
        "Use copy_game to start from an existing game instead."
    )
    async def create_game(
        name: Annotated[str, Field(min_length=1, max_length=100, description="Unique name")],
    ) -> dict[str, Any]:
        name = new_name_ok(name)
        try:
            gid = get_active().store.create_game(name)
        except StoreError as e:
            raise ToolError(str(e)) from e
        return {"ok": True, "game_id": gid, "name": name}

    @mcp.tool(
        description="Copy a game's content (clues, Daily Doubles, Final and its note, tiebreaker, "
        "team names and the color theme) into a new game, e.g. a rehearsal copy. Live state "
        "(scores, progress) is not copied."
    )
    async def copy_game(
        source: Annotated[int | str, Field(description="Game id or exact name to copy")],
        new_name: Annotated[str, Field(min_length=1, max_length=100)],
    ) -> dict[str, Any]:
        store = get_active().store
        new_name = new_name_ok(new_name)
        try:
            gid = store.copy_game(resolve(source), new_name)
        except StoreError as e:
            raise ToolError(str(e)) from e
        return {"ok": True, "game_id": gid, "name": new_name}

    @mcp.tool(
        description="Make a game the active one: the board, host and phones switch to it at once, "
        "resuming that game's saved scores/progress (or a fresh start). Don't do this mid-party "
        "unless asked."
    )
    async def set_active_game(
        game: Annotated[int | str, Field(description="Game id or name")],
    ) -> dict[str, Any]:
        active = get_active()
        gid = resolve(game)
        active.switch(gid)
        return {"ok": True, "active_game_id": gid}

    @mcp.tool(
        description="Write one whole category: its title and all 5 clues, top ($200/$400) to "
        "bottom ($1,000/$2,000). Replaces what was there. Each clue needs `clue` (read aloud) and "
        "`response` (what players say); `daily_double` is optional and, when omitted, keeps the "
        "slot's current flag (flagging more than the round allows is refused); `note` omitted "
        "keeps the slot's current note unless its response changed (then it is cleared), and an "
        "empty note clears it; `intro` likewise keeps the category's current intro when omitted. "
        + TERMS
    )
    async def set_category(
        round: RoundArg,
        category: CategoryArg,
        title: Annotated[str, Field(description="Category title as shown on the board")],
        clues: Annotated[
            list[ClueIn],
            Field(min_length=NUM_ROWS, max_length=NUM_ROWS, description="Exactly 5, top to bottom"),
        ],
        intro: IntroArg = None,
        game: GameArg = None,
    ) -> dict[str, Any]:
        def fn(g: Game) -> None:
            cat = g.round(round).categories[category - 1]
            cat.title = title.strip()
            if intro is not None:
                cat.intro = intro.strip()
            flagged: set[tuple[int, int]] = set()
            for ri, (slot, new) in enumerate(zip(cat.clues, clues, strict=True)):
                if new.note is not None:
                    slot.note = new.note
                elif not _same_response(slot.response, new.response):
                    slot.note = ""  # the old note belonged to the old response
                slot.clue, slot.response = new.clue, new.response
                if new.daily_double is not None:
                    slot.daily_double = new.daily_double
                    if new.daily_double:
                        flagged.add((category - 1, ri))
            _check_daily_doubles(g, round, flagged)

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active, round=round, category=category)

    @mcp.tool(
        description="Set only a category's intro: " + INTRO_TERM + " A blank intro clears it."
    )
    async def set_category_intro(
        round: RoundArg,
        category: CategoryArg,
        intro: Annotated[str, Field(description="The intro line; blank clears it")],
        game: GameArg = None,
    ) -> dict[str, Any]:
        def fn(g: Game) -> None:
            g.round(round).categories[category - 1].intro = intro.strip()

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active, round=round, category=category)

    @mcp.tool(
        description="Change one clue. Address it by round + category + row (1-5) or dollar value. "
        "Only the fields you pass change (e.g. just fix a typo in the response). Flagging a Daily "
        "Double beyond the round's allowance is refused. " + TERMS
    )
    async def update_clue(
        round: RoundArg,
        category: CategoryArg,
        row: Annotated[int | None, Field(ge=1, le=NUM_ROWS, description="Row 1-5")] = None,
        value: Annotated[int | None, Field(description="Dollar value instead of row")] = None,
        clue: Annotated[str | None, Field(description="New clue text (read aloud)")] = None,
        response: Annotated[str | None, Field(description="New response (players say)")] = None,
        note: Annotated[
            str | None,
            Field(description="New host-only note (pronunciation, acceptable alternates)."),
        ] = None,
        daily_double: bool | None = None,
        game: GameArg = None,
    ) -> dict[str, Any]:
        r = _row(round, row, value)

        def fn(g: Game) -> None:
            slot = g.round(round).categories[category - 1].clues[r]
            if clue is not None:
                slot.clue = clue
            if response is not None:
                slot.response = response
            if note is not None:
                slot.note = note
            if daily_double is not None:
                slot.daily_double = daily_double
                if daily_double:
                    _check_daily_doubles(g, round, {(category - 1, r)})

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active, value=clue_value(round, r))

    @mcp.tool(
        description="Set a round's Daily Doubles: exactly these cells get the flag, every other "
        "cell in that round loses it. Single takes 1, double takes 2; give fewer (or none) and the "
        "rest are placed randomly at the round's first pick. Once a round's first clue is "
        "picked, its Daily Doubles are locked for that game."
    )
    async def set_daily_doubles(
        round: RoundArg,
        cells: Annotated[list[CellIn], Field(description="Cells to mark, by category + row/value")],
        game: GameArg = None,
    ) -> dict[str, Any]:
        want = DAILY_DOUBLE_COUNT[round]
        picked = {(c.category - 1, _row(round, c.row, c.value)) for c in cells}
        if len(picked) > want:
            raise ToolError(f"{round} has {want} Daily Double(s); got {len(picked)}")

        def fn(g: Game) -> None:
            for ci, cat in enumerate(g.round(round).categories):
                for ri, slot in enumerate(cat.clues):
                    slot.daily_double = (ci, ri) in picked

        gid, saved, is_active = edit(game, fn)
        locked = is_active and round in get_active().engine.state.daily_doubles
        extra: dict[str, Any] = {"round": round, "cells": len(picked)}
        if locked:
            extra["warning"] = (
                "this round's first clue has already been picked; its Daily Doubles are locked "
                "for this game and won't move"
            )
        return summary(gid, saved, is_active, **extra)

    @mcp.tool(
        description="Set the Final Jeopardy category, clue, response and/or host-only note "
        "(pronunciation, acceptable alternates; shown on the host's Final screen only, never on "
        "the TV or phones). Only the fields you pass change. " + TERMS
    )
    async def set_final(
        category: str | None = None,
        clue: Annotated[str | None, Field(description="Final clue (read aloud)")] = None,
        response: Annotated[str | None, Field(description="Correct response")] = None,
        note: Annotated[
            str | None,
            Field(description="Host-only note (pronunciation, alternates); blank clears it"),
        ] = None,
        game: GameArg = None,
    ) -> dict[str, Any]:
        def fn(g: Game) -> None:
            if category is not None:
                g.final.category = category
            if clue is not None:
                g.final.clue = clue
            if response is not None:
                g.final.response = response
            if note is not None:
                g.final.note = note

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active)

    @mcp.tool(
        description="Set the tiebreaker: one extra clue played only if Final ends with two or "
        "more teams tied for first (the tied teams buzz in; it never changes scores). Optional, "
        "but worth having. Only the fields you pass change. " + TERMS
    )
    async def set_tiebreaker(
        category: Annotated[str | None, Field(description="Tiebreaker category")] = None,
        clue: Annotated[str | None, Field(description="Tiebreaker clue (read aloud)")] = None,
        response: Annotated[
            str | None, Field(description="Correct response (what players must say)")
        ] = None,
        note: Annotated[
            str | None, Field(description="Host-only note (pronunciation, alternates)")
        ] = None,
        game: GameArg = None,
    ) -> dict[str, Any]:
        def fn(g: Game) -> None:
            tb = g.tiebreaker
            if category is not None:
                tb.category = category
            if clue is not None:
                tb.clue = clue
            if response is not None:
                tb.response = response
            if note is not None:
                tb.note = note

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active)

    @mcp.tool(
        description="Rename the three teams (podiums left, center, right as seen on the TV). "
        f"Only the names you pass change; a blank name resets that team to its default "
        f"(Left/Center/Right); max {MAX_TEAM_NAME_LEN} characters. The host can also rename "
        "teams from the host phone's Settings sheet."
    )
    async def set_team_names(
        left: str | None = None,
        center: str | None = None,
        right: str | None = None,
        game: GameArg = None,
    ) -> dict[str, Any]:
        new = {"left": left, "center": center, "right": right}

        def fn(g: Game) -> None:
            apply_team_names(g, new)

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active, team_names={t: saved.team_name(t) for t in TEAMS})

    THEME_TERMS = (
        "Themes are per game and colors only: each slot is a #rrggbb color ("
        + ", ".join(THEME_SLOTS)
        + "); slots left out keep their default. Keep text readable on board, accent on board "
        "and ink, and the three team colors distinct. Related slots you leave out are filled in "
        "automatically (board -> board_light, board_deep, ink, control; wrong -> buzzer, "
        "times_up), "
        "so a few colors are enough and the default blue/red never shows through; set them "
        "explicitly to override. See get_theme_spec for what each slot paints."
    )

    @mcp.tool(
        description="List every theme color slot with its default #rrggbb and what it paints. "
        + THEME_TERMS
    )
    async def get_theme_spec() -> dict[str, Any]:
        return {
            "slots": [
                {"name": s.name, "default": s.default, "paints": s.paints}
                for s in THEME_SLOTS.values()
            ]
        }

    @mcp.tool(
        description="A game's theme: `theme` is its overrides, `filled` the slots derived "
        "automatically "
        "from them, `palette` the effective color of every slot. " + THEME_TERMS
    )
    async def get_theme(game: GameArg = None) -> dict[str, Any]:
        gid = resolve(game)
        theme = dict(get_active().store.get_game(gid).theme)
        full = expand_theme(theme)
        filled = {k: v for k, v in full.items() if k not in theme}
        return {
            "game_id": gid,
            "theme": theme,
            "filled": filled,
            "palette": effective_palette(full),
        }

    @mcp.tool(
        description="Set a game's color theme. `colors` maps slot -> #rrggbb and is merged into "
        "the current overrides (a blank string removes that slot's override); `reset` clears all "
        "overrides first (alone it restores the default look). Applies live to the board and "
        "phones if the game is active; scores are untouched. " + THEME_TERMS
    )
    async def set_theme(
        colors: Annotated[
            dict[str, str] | None, Field(description="Slot -> #rrggbb; blank removes a slot")
        ] = None,
        reset: Annotated[bool, Field(description="Clear all overrides before applying")] = False,
        game: GameArg = None,
    ) -> dict[str, Any]:
        new = colors or {}

        def fn(g: Game) -> None:
            apply_theme(g, new, reset=reset)

        gid, saved, is_active = edit(game, fn)
        return summary(gid, saved, is_active, theme=dict(saved.theme))

    @mcp.tool(
        description="Rename a game. Scores and saved progress stay with it (it is the same game). "
        "The new name must be unique, 1-100 characters and not all digits."
    )
    async def rename_game(
        game: Annotated[int | str, Field(description="Game id or current exact name")],
        new_name: Annotated[str, Field(min_length=1, max_length=100)],
    ) -> dict[str, Any]:
        active = get_active()
        gid = resolve(game)
        new_name = new_name_ok(new_name)
        try:
            active.store.rename_game(gid, new_name)
        except StoreError as e:
            raise ToolError(str(e)) from e
        active.reload_content()  # nudges the hub to refresh the host's game list
        return {"ok": True, "game_id": gid, "name": new_name, "active": gid == active.game_id}

    @mcp.tool(
        description="Permanently delete a game, its clues and its saved scores/progress. "
        "`confirm_name` must be the game's exact name. The active game can't be deleted "
        "(switch to another with set_active_game first)."
    )
    async def delete_game(
        game: Annotated[int | str, Field(description="Game id or exact name")],
        confirm_name: Annotated[str, Field(description="The game's exact name, to confirm")],
    ) -> dict[str, Any]:
        active = get_active()
        gid = resolve(game)
        name = next(g.name for g in active.store.list_games() if g.id == gid)
        if confirm_name != name:
            raise ToolError(f"confirm_name must be the exact name {name!r}; nothing deleted")
        try:
            active.store.delete_game(gid)
        except StoreError as e:
            raise ToolError(str(e)) from e
        active.reload_content()
        return {"ok": True, "deleted_id": gid, "deleted_name": name}

    @mcp.tool(
        description="Reset a game's scores and progress to a fresh start; the clues, Daily "
        "Doubles, theme and timer settings stay. Same as Scores > Reset game on the host phone "
        "(if the game is active it resets live on the board and phones). `confirm_name` must be "
        "the game's exact name."
    )
    async def reset_game(
        game: Annotated[int | str, Field(description="Game id or exact name")],
        confirm_name: Annotated[str, Field(description="The game's exact name, to confirm")],
    ) -> dict[str, Any]:
        active = get_active()
        gid = resolve(game)
        name = next(g.name for g in active.store.list_games() if g.id == gid)
        if confirm_name != name:
            raise ToolError(f"confirm_name must be the exact name {name!r}; nothing reset")
        is_active = gid == active.game_id
        if is_active:
            active.engine.reset_game()
        else:
            active.store.clear_live_state(gid)
        return {"ok": True, "game_id": gid, "name": name, "active": is_active}

    @mcp.tool(
        description="Create a new game from one JSON object in the shape get_game returns "
        "(`name`, `team_names`, `theme`, `single` and `double` as 6 categories of exactly 5 "
        "clues in order, `final`, `tiebreaker`; `id` and `active` are ignored; `category`, `row` "
        "and `value` must match their position if present). All or nothing: any problem is "
        "refused and nothing is created. Never overwrites an existing game and never becomes "
        "active. Returns the validate_game results for the new game."
    )
    async def import_game(
        game: Annotated[dict[str, Any], Field(description="A get_game-shaped game object")],
        name: Annotated[
            str | None,
            Field(max_length=100, description="Name for the new game; defaults to game.name"),
        ] = None,
    ) -> dict[str, Any]:
        raw = name if name is not None else game.get("name")
        if not isinstance(raw, str) or not raw.strip():
            raise ToolError("give a name (the `name` argument or game.name)")
        new_name = new_name_ok(raw)
        if len(new_name) > 100:
            raise ToolError("game name is too long (max 100 characters)")
        built = game_from_import(game)
        store = get_active().store
        try:
            gid = store.create_game(new_name, built)
        except StoreError as e:
            raise ToolError(str(e)) from e
        get_active().reload_content()
        saved = store.get_game(gid)
        problems = saved.validate()
        return {
            "ok": True,
            "game_id": gid,
            "name": new_name,
            "ready": not problems,
            "problems": problems,
            "warnings": saved.warnings(),
        }

    @mcp.tool(
        description="Check a game is ready to play: `problems` lists empty titles, missing clues "
        "or responses, too many Daily Doubles and an incomplete Final (empty = ready). `warnings` "
        "lists things worth fixing that don't block play (each names the round, plus the "
        "category and row when it applies): "
        "fewer Daily Doubles flagged than the round allows (the rest are placed randomly); "
        "a missing tiebreaker; answer leaks (a meaningful word from the response, or from the "
        'alternates after "Accept:" in the note, up to the next label like "Src:" or "Not:", '
        "appears in the clue, category title or intro; also Final and the tiebreaker; text "
        'after "Not:" is ignored; put "Accept:" last in a note); duplicate responses '
        "anywhere on the board; and long text (category title over 20 characters or a word over "
        "10 letters, clue over 250, response over 40, team name over 15)."
    )
    async def validate_game(game: GameArg = None) -> dict[str, Any]:
        active = get_active()
        gid = resolve(game)
        g = active.store.get_game(gid)
        problems = g.validate()
        warnings = g.warnings()
        return {"game_id": gid, "ready": not problems, "problems": problems, "warnings": warnings}

    return mcp
