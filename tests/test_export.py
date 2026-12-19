"""`python -m mad_xix.export`: every game's content plus live state and named scores."""

from __future__ import annotations

from pathlib import Path

from mad_xix.demo import seed_demo
from mad_xix.export import export_db
from mad_xix.store import GameStore


def test_export_includes_content_live_state_and_scores(tmp_path: Path) -> None:
    db = tmp_path / "game.db"
    store = GameStore(db)
    other = store.create_game("Main")
    gid = seed_demo(store)
    store.update_game(gid, lambda g: setattr(g.tiebreaker, "clue", "Sudden death"))
    store.update_game(gid, lambda g: g.theme.update(accent="#c8102e"))
    store.save_live_state(gid, {"seq": 7, "scores": {"left": 1200, "right": -400}})
    store.close()

    out = export_db(db)

    assert out["active_game_id"] == gid
    by_id = {g["id"]: g for g in out["games"]}
    assert set(by_id) == {other, gid}
    demo = by_id[gid]
    assert demo["active"] is True
    assert demo["live_state"]["seq"] == 7
    assert list(demo["scores"].values()) == [1200, 0, -400]
    assert demo["content"]["final"]["category"] == "Inventions"
    assert demo["content"]["tiebreaker"]["clue"] == "Sudden death"
    assert demo["content"]["theme"] == {"accent": "#c8102e"}
    intro = demo["content"]["single"]["categories"][0]["intro"]
    assert intro == "Every response is a capital city."
    assert by_id[other]["live_state"] is None
