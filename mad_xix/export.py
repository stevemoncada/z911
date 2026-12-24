"""Dump every game (clues + live state/scores) from a MAD XIX database as JSON, plus Steve's
solo clue ratings: ``rating_dimensions``, ``clue_ratings`` and every ``taste_profile`` version
(restore those with ``python -m mad_xix.import_ratings``). Solo runs aren't exported.

    MAD_XIX_DB=path python -m mad_xix.export > game.json

Used by ``make export-game`` (runs on the EC2 instance, see CLAUDE.md "Z911GameStack") to save
the final game into the repo before the instance is destroyed. Read-only apart from SQLite's
own schema check; safe while the server is running (WAL).
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .content import TEAMS
from .store import GameStore


def export_db(path: str | Path) -> dict[str, Any]:
    store = GameStore(path)
    try:
        games: list[dict[str, Any]] = []
        for info in store.list_games():
            game = store.get_game(info.id)
            live = store.load_live_state(info.id)
            scores = (live or {}).get("scores") or {}
            games.append(
                {
                    "id": info.id,
                    "name": info.name,
                    "active": info.active,
                    "updated_at": info.updated_at,
                    "scores": {game.team_name(t): int(scores.get(t, 0)) for t in TEAMS},
                    "content": game.to_dict(),
                    "live_state": live,
                }
            )
        return {
            "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "active_game_id": store.active_game_id(),
            "games": games,
            **store.export_ratings(),
        }
    finally:
        store.close()


def main() -> None:
    path = os.environ.get("MAD_XIX_DB", "mad_xix.db")
    if not Path(path).is_file():
        raise SystemExit(f"no database at {path}")
    json.dump(export_db(path), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
