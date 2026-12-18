"""Load the placeholder smoke-test game ("Demo") via the MCP clue-editor tools and make it active.

    make seed-rehearsal-game            # on production (stops the service, loads, restarts)
    MAD_XIX_DB=path uv run python -m mad_xix.rehearsal

Every write goes through the real tool implementations (``mad_xix.editor.build_editor``) via an
in-process MCP client: ``create_game``, ``set_category`` x12, ``set_daily_doubles``,
``set_final``, ``set_tiebreaker``, ``set_team_names``, ``validate_game`` (must come back ready,
with no warnings) and
``set_active_game``. Only the HTTP + Clerk OAuth hop is skipped (that one needs Steve's Claude
Desktop sign-in).

Idempotent: re-running rewrites the same content into the existing "Demo" game; its live
state (scores/progress) is kept. A running server keeps its in-memory active game, so run this
with the service stopped and start it afterwards (``make seed-rehearsal-game`` does).

The content is deterministic so ``scripts/smoke_prod.py`` knows every response and note and can
assert none of them reach a public view before the reveal.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from mcp.client.client import Client

from .clock import ManualScheduler
from .content import NUM_CATEGORIES, NUM_ROWS, ROUNDS, RoundId, TeamId, clue_value
from .editor import build_editor
from .store import ActiveGame, GameStore, open_active_engine

REHEARSAL_GAME_NAME = "Demo"  # was "Rehearsal" until Z91-1035

# Authored Daily Doubles, 1-based (category, row): 1 in Single, 2 in Double.
DAILY_DOUBLES: dict[RoundId, list[tuple[int, int]]] = {
    "single": [(3, 4)],
    "double": [(2, 3), (5, 5)],
}

TEAM_NAMES: dict[TeamId, str] = {
    "left": "Team Left",
    "center": "Team Center",
    "right": "Team Right",
}

FINAL_CATEGORY = "Rehearsal Final"
FINAL_CLUE = "Placeholder Final clue: every team types any response on their phone"
FINAL_RESPONSE = "What is the rehearsal Final response?"

TIEBREAKER_CATEGORY = "Rehearsal Tiebreaker"
TIEBREAKER_CLUE = "Placeholder tiebreaker clue: only the tied teams may buzz"
TIEBREAKER_RESPONSE = "What is the rehearsal tiebreaker response?"
TIEBREAKER_NOTE = "Host-only tiebreaker note"

_PREFIX: dict[RoundId, str] = {"single": "S", "double": "D"}


def tag(round_id: RoundId, category: int, row: int) -> str:
    """Unique cell tag, 1-based: ``S3-$800``."""
    return f"{_PREFIX[round_id]}{category}-${clue_value(round_id, row - 1)}"


def category_title(round_id: RoundId, category: int) -> str:
    return f"{'Single' if round_id == 'single' else 'Double'} Category {category}"


def clue_text(round_id: RoundId, category: int, row: int) -> str:
    return (
        f"Placeholder clue {tag(round_id, category, row)}: the host reads this, "
        "then opens the buzzers"
    )


def response_text(round_id: RoundId, category: int, row: int) -> str:
    return f"What is response {tag(round_id, category, row)}?"


def note_text(round_id: RoundId, category: int, row: int) -> str:
    """Host-only note (an aside for the host, never shown to players)."""
    return f"Host-only note {tag(round_id, category, row)}"


def intro_text(round_id: RoundId, category: int) -> str:
    """The category's intro line, read aloud during the category reveal (it says how the
    category works, never anything about a response). Host phone only."""
    return (
        f"Intro {_PREFIX[round_id]}{category}: every clue here is a placeholder, "
        "so any answer will do"
    )


def all_secrets() -> list[str]:
    """Every response, note and category intro in the game (public views must hide responses
    until revealed, and never carry notes or intros)."""
    out = [FINAL_RESPONSE, TIEBREAKER_RESPONSE, TIEBREAKER_NOTE]
    for rid in ROUNDS:
        for c in range(1, NUM_CATEGORIES + 1):
            out.append(intro_text(rid, c))
            for r in range(1, NUM_ROWS + 1):
                out += [response_text(rid, c, r), note_text(rid, c, r)]
    return out


async def _call(client: Client, tool: str, **args: Any) -> dict[str, Any]:
    res = await client.call_tool(tool, args)
    if res.is_error:
        text = " ".join(getattr(p, "text", "") for p in res.content)
        raise SystemExit(f"{tool} failed: {text}")
    assert isinstance(res.structured_content, dict)
    return res.structured_content


async def load_rehearsal(active: ActiveGame) -> dict[str, Any]:
    """Write the Rehearsal game through the MCP tools, validate it, make it active."""
    name = REHEARSAL_GAME_NAME
    async with Client(build_editor(lambda: active)) as c:
        games = (await _call(c, "list_games"))["games"]
        if not any(g["name"] == name for g in games):
            await _call(c, "create_game", name=name)
        for rid in ROUNDS:
            for cat in range(1, NUM_CATEGORIES + 1):
                clues = [
                    {
                        "clue": clue_text(rid, cat, row),
                        "response": response_text(rid, cat, row),
                        "note": note_text(rid, cat, row),
                    }
                    for row in range(1, NUM_ROWS + 1)
                ]
                await _call(
                    c,
                    "set_category",
                    round=rid,
                    category=cat,
                    title=category_title(rid, cat),
                    clues=clues,
                    intro=intro_text(rid, cat),
                    game=name,
                )
            cells = [{"category": cat, "row": row} for cat, row in DAILY_DOUBLES[rid]]
            await _call(c, "set_daily_doubles", round=rid, cells=cells, game=name)
        await _call(
            c,
            "set_final",
            category=FINAL_CATEGORY,
            clue=FINAL_CLUE,
            response=FINAL_RESPONSE,
            game=name,
        )
        await _call(
            c,
            "set_tiebreaker",
            category=TIEBREAKER_CATEGORY,
            clue=TIEBREAKER_CLUE,
            response=TIEBREAKER_RESPONSE,
            note=TIEBREAKER_NOTE,
            game=name,
        )
        await _call(c, "set_team_names", game=name, **TEAM_NAMES)
        validation = await _call(c, "validate_game", game=name)
        if not validation["ready"] or validation["warnings"]:
            raise SystemExit(
                f"Rehearsal is not ready: {validation['problems']} {validation['warnings']}"
            )
        await _call(c, "set_active_game", game=name)
        listed = (await _call(c, "list_games"))["games"]
    return {"validate_game": validation, "games": listed}


def main() -> None:
    path = os.environ.get("MAD_XIX_DB", "mad_xix.db")
    store = GameStore(path)
    try:
        active = open_active_engine(store, ManualScheduler())
        result = asyncio.run(load_rehearsal(active))
    finally:
        store.close()
    print(json.dumps(result, indent=2))
    print(f"Loaded {REHEARSAL_GAME_NAME!r} into {path} and made it active.", file=sys.stderr)


if __name__ == "__main__":
    main()
