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
from .store import (
    MAX_PROFILE_BYTES,
    SCORE_MAX,
    SCORE_MIN,
    ActiveGame,
    ClueRating,
    RatingDimension,
    RatingError,
    StoreError,
)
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

RATING_SCALE = (
    "Clue ratings come from Steve's solo runs (phone sliders on a revealed clue). Each "
    "dimension is a 7-stop slider scored -3..+3: -3 = the dimension's `low_label`, +3 = its "
    "`high_label`. The center is 0 = not set, so 0 never appears in stored scores: a rating "
    "holds only the sliders he moved (plus an optional free-text note, which outranks the "
    "numbers). Difficulty-style dimensions (`relative_to_value`) are judged relative to the "
    "clue's dollar value: +3 = 'too hard for $N', not hard in absolute terms. Ratings, "
    "dimensions and the taste profile are global (not per user)."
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

    # ---- clue ratings + taste profile (Z91-1062; spec 2026-12-24-solo-clue-ratings) -----------

    def dim_label(dims: dict[str, RatingDimension], key: str) -> str:
        d = dims.get(key)
        if d is None:
            return key
        return f"{d.label} (hidden)" if d.hidden else d.label

    def rating_item(r: ClueRating, dims: dict[str, RatingDimension]) -> dict[str, Any]:
        return {
            "id": r.id,
            "round": r.round,
            "category": r.cat + 1 if r.round != "final" else 0,
            "row": r.row + 1 if r.round != "final" else 0,
            "snapshot": r.snapshot,
            "outcome": r.outcome,
            "buzz_ms": r.buzz_ms,
            "scores": {dim_label(dims, k): v for k, v in r.scores.items()},
            "note": r.note,
            "game_id": r.game_id,
            "run_id": r.run_id,
            "created_at": r.created_at,
            "updated_at": r.updated_at,
        }

    def short(text: Any, n: int = 120) -> str:
        t = " ".join(str(text or "").split())
        return t if len(t) <= n else t[: n - 1] + "…"

    def ratings_summary(rows: list[ClueRating], dims: dict[str, RatingDimension]) -> dict[str, Any]:
        per: dict[str, list[tuple[int, ClueRating]]] = {}
        for r in rows:
            for k, v in r.scores.items():
                per.setdefault(k, []).append((v, r))

        def brief(v: int, r: ClueRating) -> dict[str, Any]:
            snap = r.snapshot
            return {
                "id": r.id,
                "score": v,
                "category": snap.get("category_title"),
                "value": snap.get("value"),
                "clue": short(snap.get("clue")),
                "response": short(snap.get("response"), 60),
            }

        order = {k: i for i, k in enumerate(dims)}
        out: dict[str, Any] = {}
        for k in sorted(per, key=lambda k: (order.get(k, len(order)), k)):
            vals = per[k]
            ranked = sorted(vals, key=lambda t: (t[0], -t[1].updated_at))
            low = [brief(v, r) for v, r in ranked if v < 0][:3]
            high = [brief(v, r) for v, r in reversed(ranked) if v > 0][:3]
            out[dim_label(dims, k)] = {
                "key": k,
                "rated": len(vals),
                "average": round(sum(v for v, _ in vals) / len(vals), 2),
                "lowest": low,
                "highest": high,
            }
        return {
            "count": len(rows),
            "with_note": sum(1 for r in rows if r.note),
            "dimensions": out,
        }

    def all_dims() -> dict[str, RatingDimension]:
        return {d.key: d for d in get_active().store.list_rating_dimensions(include_hidden=True)}

    @mcp.tool(
        description="List the clue-rating dimensions (the sliders on Steve's solo phone page) in "
        "display order: key, label, low_label (-3 end), high_label (+3 end), position, "
        "relative_to_value, hidden. Hidden ones are off the phone but their ratings stay "
        "readable; pass include_hidden to see them. " + RATING_SCALE
    )
    async def list_rating_dimensions(
        include_hidden: Annotated[bool, Field(description="Also list hidden dimensions")] = False,
    ) -> dict[str, Any]:
        dims = get_active().store.list_rating_dimensions(include_hidden=include_hidden)
        return {"dimensions": [d.to_dict() | {"hidden": d.hidden} for d in dims]}

    @mcp.tool(
        description="Create a rating dimension (new `key`: needs low_label and high_label; label "
        "defaults from the key, it goes last unless `position` is given) or change an existing "
        "one (only the fields passed change; a key is never renamed or reused). Either way a "
        "hidden dimension is shown again. It appears on the phone from the next reveal, no "
        "deploy. Example: 'add a wordplay dimension, flat to clever' = key 'wordplay', "
        "low_label 'flat', high_label 'clever'. " + RATING_SCALE
    )
    async def set_rating_dimension(
        key: Annotated[str, Field(description="Stable slug: a-z, 0-9, _ (letter first, max 32)")],
        label: Annotated[str | None, Field(description="Shown name, e.g. 'Wordplay'")] = None,
        low_label: Annotated[str | None, Field(description="The -3 end, e.g. 'flat'")] = None,
        high_label: Annotated[str | None, Field(description="The +3 end, e.g. 'clever'")] = None,
        position: Annotated[int | None, Field(description="Display order (lower first)")] = None,
        relative_to_value: Annotated[
            bool | None,
            Field(description="True for difficulty-style dimensions judged against the value"),
        ] = None,
    ) -> dict[str, Any]:
        try:
            d = get_active().store.set_rating_dimension(
                key,
                label=label,
                low_label=low_label,
                high_label=high_label,
                position=position,
                relative_to_value=relative_to_value,
            )
        except (RatingError, StoreError) as e:
            raise ToolError(str(e)) from e
        return {"ok": True, "dimension": d.to_dict() | {"hidden": d.hidden}}

    @mcp.tool(
        description="Hide a rating dimension: it leaves the phone sliders, but nothing is "
        "deleted; its ratings stay and get_clue_ratings still returns them (label marked "
        "'(hidden)'). set_rating_dimension on the key shows it again."
    )
    async def hide_rating_dimension(
        key: Annotated[str, Field(description="Dimension key")],
    ) -> dict[str, Any]:
        try:
            d = get_active().store.hide_rating_dimension(key)
        except StoreError as e:
            raise ToolError(str(e)) from e
        return {"ok": True, "dimension": d.to_dict() | {"hidden": d.hidden}}

    @mcp.tool(
        description="Read Steve's clue ratings, newest `updated_at` first, `limit` per page; "
        "pass the returned `next_cursor` (null at the end) to get the next page with the same "
        "filters. Each item: the clue `snapshot` as it was revealed (game_name, round, "
        "category_title, category_intro, value, daily_double, wager, clue, response, note), "
        "`outcome` (right / wrong / unanswered / null), `buzz_ms` (buzzers open to his winning "
        "buzz; null for no buzz, Daily Doubles and Final), `scores` keyed by dimension label "
        "('(hidden)' marks a hidden one), his `note`, `created_at` / `updated_at` (epoch "
        "seconds). The first page (no cursor) also carries a `summary` of every matching "
        "rating: count, per-dimension averages and the most extreme low/high ones. Filters: "
        "`since` (epoch seconds, or 'last_refresh' = the current taste profile's "
        "refreshed_through; all ratings before the first profile), `game`, `dimension` (key or "
        "label) with optional `min` / `max` scores, `has_note`. " + RATING_SCALE
    )
    async def get_clue_ratings(
        since: Annotated[
            float | str | None,
            Field(description="Epoch seconds (exclusive) or 'last_refresh'"),
        ] = None,
        game: Annotated[
            int | str | None,
            Field(description="Game id or exact name; omit for every game (and deleted ones)"),
        ] = None,
        dimension: Annotated[
            str | None, Field(description="Only ratings that scored this dimension (key or label)")
        ] = None,
        min: Annotated[  # noqa: A002 - the spec's argument name
            int | None, Field(ge=SCORE_MIN, le=SCORE_MAX, description="Lowest score (-3..3)")
        ] = None,
        max: Annotated[  # noqa: A002
            int | None, Field(ge=SCORE_MIN, le=SCORE_MAX, description="Highest score (-3..3)")
        ] = None,
        has_note: Annotated[
            bool | None, Field(description="True: only with a note; false: only without")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=500, description="Page size (1-500)")] = 100,
        cursor: Annotated[str | None, Field(description="next_cursor from the last page")] = None,
    ) -> dict[str, Any]:
        store = get_active().store
        dims = all_dims()
        since_ts: float | None
        if since is None or since == "":
            since_ts = None
        elif since == "last_refresh":
            prof = store.latest_taste_profile()
            since_ts = None if prof is None else prof.refreshed_through
        elif isinstance(since, str):
            try:
                since_ts = float(since)
            except ValueError as e:
                raise ToolError("since must be epoch seconds or 'last_refresh'") from e
        else:
            since_ts = float(since)
        dim_key = None
        if dimension:
            if dimension in dims:
                dim_key = dimension
            else:
                hit = [k for k, d in dims.items() if d.label.casefold() == dimension.casefold()]
                if not hit:
                    keys = ", ".join(dims)
                    raise ToolError(f"unknown rating dimension {dimension!r}; keys: {keys}")
                dim_key = hit[0]
        filters: dict[str, Any] = {
            "since": since_ts,
            "game_id": None if game is None or game == "" else resolve(game),
            "dimension": dim_key,
            "min_score": min,
            "max_score": max,
            "has_note": has_note,
        }
        try:
            items, nxt = store.list_clue_ratings(**filters, limit=limit, cursor=cursor)
            out: dict[str, Any] = {
                "since": since_ts,
                "items": [rating_item(r, dims) for r in items],
                "next_cursor": nxt,
            }
            if not cursor:
                every: list[ClueRating] = []
                page: str | None = None
                while True:
                    got, page = store.list_clue_ratings(**filters, limit=500, cursor=page)
                    every += got
                    if page is None:
                        break
                out["summary"] = ratings_summary(every, dims)
        except RatingError as e:
            raise ToolError(str(e)) from e
        return out

    @mcp.tool(
        description="Steve's current clue-taste profile: `body` (Markdown; his standing "
        "preferences for writing clues), `version`, `refreshed_through` (the newest rating "
        "updated_at the profile covers), `created_at`, and `ratings_since_refresh` (ratings "
        "saved or changed since then: 25 or more means a refresh is due). Before the first "
        "save the body is empty and version null. " + RATING_SCALE
    )
    async def get_taste_profile() -> dict[str, Any]:
        store = get_active().store
        prof = store.latest_taste_profile()
        since = None if prof is None else prof.refreshed_through
        base = (
            {"body": "", "version": None, "refreshed_through": None, "created_at": None}
            if prof is None
            else prof.to_dict()
        )
        return base | {"ratings_since_refresh": store.count_clue_ratings(since=since)}

    @mcp.tool(
        description="Save a new version of Steve's clue-taste profile (append-only; the old ones "
        "stay in get_taste_profile_history). Show Steve the changes and get his OK before "
        "calling. `body` is the whole Markdown profile (max "
        f"{MAX_PROFILE_BYTES // 1024} KB; aim for under ~15 KB): '# Steve's clue taste (vN, "
        "through <date>, from N ratings)' then '## Principles', '## Calibration', '## Loved', "
        "'## Avoid', '## Open questions'. `refreshed_through` = the `updated_at` of the newest "
        "rating this refresh covered (so get_clue_ratings(since='last_refresh') starts after "
        "it). To roll back, save an old version's body again."
    )
    async def save_taste_profile(
        body: Annotated[str, Field(description="The full Markdown profile")],
        refreshed_through: Annotated[
            float | None,
            Field(description="updated_at (epoch seconds) of the newest rating covered"),
        ],
    ) -> dict[str, Any]:
        try:
            prof = get_active().store.save_taste_profile(body, refreshed_through)
        except RatingError as e:
            raise ToolError(str(e)) from e
        return {"ok": True} | prof.to_dict()

    @mcp.tool(
        description="Past taste-profile versions, newest first (body, version, "
        "refreshed_through, created_at), for comparing or rolling back (save an old body "
        "again with save_taste_profile)."
    )
    async def get_taste_profile_history(
        limit: Annotated[int, Field(ge=1, le=100, description="How many versions")] = 5,
    ) -> dict[str, Any]:
        rows = get_active().store.taste_profile_history(limit)
        return {"versions": [p.to_dict() for p in rows]}

    return mcp
