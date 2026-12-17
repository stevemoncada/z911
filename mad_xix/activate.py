"""Fallback for switching the active game without Claude Desktop (``make activate-game``).

    MAD_XIX_DB=path python -m mad_xix.activate "Game name or id"   # no args: list games

Writes the ``active_game`` row (each game keeps its own saved live state, so switching back
resumes it) and carries the outgoing game's timer settings into the incoming game's live state.
A running server keeps its in-memory game: stop it first and start it afterwards
(``make activate-game GAME=...`` does). With the server up, prefer the MCP ``set_active_game``
tool, which switches live.
"""

from __future__ import annotations

import os
import sys

from .store import GameStore, StoreError, activate_offline


def main(argv: list[str]) -> None:
    store = GameStore(os.environ.get("MAD_XIX_DB", "mad_xix.db"))
    try:
        if argv:
            name = " ".join(argv)
            try:
                gid = int(name) if name.isdigit() else store.game_id_by_name(name)
                activate_offline(store, gid)
            except StoreError as e:
                raise SystemExit(f"{e}") from e
        for g in store.list_games():
            print(f"{'*' if g.active else ' '} #{g.id} {g.name}")
    finally:
        store.close()


if __name__ == "__main__":
    main(sys.argv[1:])
