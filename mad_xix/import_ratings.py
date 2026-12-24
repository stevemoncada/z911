"""Restore solo clue ratings from a ``mad_xix.export`` file into a MAD XIX database.

    MAD_XIX_DB=path python -m mad_xix.import_ratings exports/mad-xix-<ts>.json

Loads ``rating_dimensions`` (merged by key), ``clue_ratings`` (inserted with ``run_id`` /
``game_id`` NULL: their snapshots carry the text) and ``taste_profile`` versions (appended in
order). Idempotent: running it twice adds nothing the second time (see
``GameStore.import_ratings``). Everything else in the export is ignored. Used by
``make import-ratings FILE=...`` (on the EC2 instance over SSM). Safe while the server runs (WAL).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .store import GameStore, RatingError


def import_file(db: str | Path, export_path: str | Path) -> dict[str, int]:
    data = json.loads(Path(export_path).read_text())
    if not isinstance(data, dict):
        raise RatingError("the export must be a JSON object")
    store = GameStore(db)
    try:
        return store.import_ratings(data)
    finally:
        store.close()


def main(argv: list[str]) -> None:
    if len(argv) != 1:
        raise SystemExit("usage: python -m mad_xix.import_ratings <export.json>")
    db = os.environ.get("MAD_XIX_DB", "mad_xix.db")
    if not Path(db).is_file():
        raise SystemExit(f"no database at {db}")
    try:
        counts = import_file(db, argv[0])
    except (OSError, ValueError) as e:
        raise SystemExit(f"import failed: {e}") from e
    print(", ".join(f"{k}: {v}" for k, v in counts.items()))


if __name__ == "__main__":
    main(sys.argv[1:])
