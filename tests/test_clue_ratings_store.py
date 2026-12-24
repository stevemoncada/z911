"""Clue-rating tables (Z91-1060): dimensions + seed, ratings upsert/delete, FKs, paging, profile,
export and the idempotent ``mad_xix.import_ratings`` restore."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from mad_xix.export import export_db
from mad_xix.import_ratings import import_file
from mad_xix.import_ratings import main as import_main
from mad_xix.solo import SoloRun
from mad_xix.store import (
    DEFAULT_RATING_DIMENSIONS,
    GameStore,
    RatingError,
    StoreError,
)
from tests.helpers import make_game


class Clock:
    def __init__(self) -> None:
        self.t = 1_700_000_000.0

    def __call__(self) -> float:
        self.t += 1.0
        return self.t


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "game.db"


@pytest.fixture
def store(db: Path) -> GameStore:
    return GameStore(db, clock=Clock())


def _run(store: GameStore, user: str = "u1") -> tuple[int, int]:
    gid = store.create_game(f"G{len(store.list_games())}", make_game())
    rid = store.create_solo_run(user, gid, SoloRun.new(make_game()).snapshot())
    return gid, rid


def _rate(
    store: GameStore,
    run_id: int | None,
    game_id: int | None,
    *,
    cat: int = 0,
    row: int = 0,
    scores: dict[str, Any] | None = None,
    note: str = "",
    clue: str = "Clue text",
    rnd: Any = "single",
) -> Any:
    return store.save_clue_rating(
        user_id="u1",
        run_id=run_id,
        game_id=game_id,
        round=rnd,
        cat=cat,
        row=row,
        snapshot={"game_name": "G", "clue": clue, "response": "R"},
        outcome="right",
        buzz_ms=1234,
        scores={"fun": 2} if scores is None else scores,
        note=note,
    )


# ---- dimensions -------------------------------------------------------------------------------


def test_seeded_dimensions_in_order(store: GameStore) -> None:
    dims = store.list_rating_dimensions()
    assert [d.key for d in dims] == [k for k, *_ in DEFAULT_RATING_DIMENSIONS]
    assert dims[0].relative_to_value and dims[0].high_label == "too hard"
    assert not any(d.relative_to_value for d in dims[1:])
    assert dims[2].label == "Category fit"


def test_seed_runs_only_on_an_empty_table(db: Path) -> None:
    s = GameStore(db)
    for d in s.list_rating_dimensions():
        if d.key != "fun":
            s.hide_rating_dimension(d.key)
    s.set_rating_dimension("fun", label="Joy")
    s.close()
    s = GameStore(db)  # reopen: no re-seed, edits and hides kept
    assert [d.key for d in s.list_rating_dimensions()] == ["fun"]
    assert s.get_rating_dimension("fun").label == "Joy"
    assert len(s.list_rating_dimensions(include_hidden=True)) == 5
    s.close()
    # Emptied by hand -> seeded again on the next open.
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM rating_dimensions")
    conn.commit()
    conn.close()
    assert len(GameStore(db).list_rating_dimensions()) == 5


def test_set_and_hide_dimension(store: GameStore) -> None:
    d = store.set_rating_dimension("wordplay", low_label="flat", high_label="clever")
    assert (d.label, d.position, d.hidden) == ("Wordplay", 5, False)
    with pytest.raises(RatingError, match="low_label"):
        store.set_rating_dimension("new_one", label="New")
    for bad in ("Bad Key", "9x", ""):
        with pytest.raises(RatingError):
            store.set_rating_dimension(bad, low_label="a", high_label="b")
    with pytest.raises(RatingError):
        store.set_rating_dimension("fun", label="  ")
    hidden = store.hide_rating_dimension("fun")
    assert hidden.hidden and hidden.hidden_at is not None
    assert store.hide_rating_dimension("fun").hidden_at == hidden.hidden_at  # idempotent
    assert "fun" not in [x.key for x in store.list_rating_dimensions()]
    shown = store.set_rating_dimension("fun", high_label="loved it!")  # shows it again
    assert not shown.hidden and shown.low_label == "meh" and shown.high_label == "loved it!"
    with pytest.raises(StoreError):
        store.hide_rating_dimension("nope")


# ---- ratings ----------------------------------------------------------------------------------


def test_upsert_replace_and_delete_on_empty(store: GameStore) -> None:
    gid, rid = _run(store)
    first = _rate(store, rid, gid, scores={"fun": 3, "difficulty": 0}, note="  nice  ")
    assert first.scores == {"fun": 3}  # 0 = unset, never stored
    assert first.note == "nice" and first.buzz_ms == 1234 and first.outcome == "right"
    again = _rate(store, rid, gid, scores={"obscurity": -2}, clue="EDITED")
    assert again.id == first.id and again.scores == {"obscurity": -2} and again.note == ""
    assert again.snapshot["clue"] == "Clue text"  # a re-save keeps the first snapshot
    assert again.created_at == first.created_at < again.updated_at
    assert store.get_clue_rating(rid, "u1", "single", 0, 0) == again
    assert _rate(store, rid, gid, scores={}, note=" ") is None  # empty -> deleted
    assert store.get_clue_rating(rid, "u1", "single", 0, 0) is None
    assert _rate(store, rid, gid, scores={}) is None  # nothing to delete: still fine


def test_validation(store: GameStore) -> None:
    gid, rid = _run(store)
    store.hide_rating_dimension("fairness")
    for scores, msg in (
        ({"fun": 4}, "from -3 to 3"),
        ({"fun": -4}, "from -3 to 3"),
        ({"fun": 1.5}, "whole number"),
        ({"fun": True}, "whole number"),
        ({"nope": 1}, "unknown"),
        ({"fairness": 1}, "hidden"),
    ):
        with pytest.raises(RatingError, match=msg):
            _rate(store, rid, gid, scores=scores)
    with pytest.raises(RatingError, match="500"):
        _rate(store, rid, gid, note="x" * 501)
    assert _rate(store, rid, gid, note="x" * 500) is not None
    with pytest.raises(RatingError):
        _rate(store, rid, gid, cat=6)
    with pytest.raises(RatingError):
        _rate(store, rid, gid, rnd="final", cat=1)
    final = _rate(store, rid, gid, rnd="final")
    assert (final.round, final.cat, final.row) == ("final", 0, 0)


def test_unique_per_run_and_clue(store: GameStore) -> None:
    gid, rid = _run(store)
    _rate(store, rid, gid)
    _rate(store, rid, gid, cat=1)
    _gid2, rid2 = _run(store)
    _rate(store, rid2, gid)
    assert len(store.list_run_ratings(rid, "u1")) == 2
    # Scoped to the user, like the solo-run methods.
    assert store.list_run_ratings(rid, "someone-else") == []
    assert store.get_clue_rating(rid, "someone-else", "single", 0, 0) is None
    # The table itself refuses a second row for the same clue in the same run.
    with pytest.raises(sqlite3.IntegrityError), store._tx() as c:
        c.execute(
            "INSERT INTO clue_ratings (user_id, run_id, round, cat, row, snapshot, scores, "
            "created_at, updated_at) VALUES ('u1', ?, 'single', 0, 0, '{}', '{}', 1, 1)",
            (rid,),
        )


def test_hidden_dimension_scores_survive_a_resave(store: GameStore) -> None:
    gid, rid = _run(store)
    _rate(store, rid, gid, scores={"fun": 2, "fairness": -1})
    store.hide_rating_dimension("fairness")
    kept = _rate(store, rid, gid, scores={"fun": 1})
    assert kept.scores == {"fun": 1, "fairness": -1}
    # Clearing every visible slider + note keeps the row while hidden scores remain.
    still = _rate(store, rid, gid, scores={})
    assert still is not None and still.scores == {"fairness": -1}


def test_fk_set_null_on_run_and_game_delete(store: GameStore) -> None:
    gid, rid = _run(store)
    other_gid, other_rid = _run(store)
    store.set_active_game(other_gid)
    _rate(store, rid, gid)
    with store._tx() as c:
        c.execute("DELETE FROM solo_runs WHERE id = ?", (rid,))
    (r,), _ = store.list_clue_ratings()
    assert r.run_id is None and r.game_id == gid
    _rate(store, other_rid, other_gid, cat=2)
    store.set_active_game(gid)
    store.delete_game(other_gid)  # cascades its runs; ratings outlive both
    rows, _ = store.list_clue_ratings()
    assert {(x.run_id, x.game_id) for x in rows} == {(None, gid), (None, None)}
    assert all(x.snapshot["clue"] == "Clue text" for x in rows)


def test_list_filters_and_cursor(store: GameStore) -> None:
    gid, rid = _run(store)
    gid2, rid2 = _run(store)
    made = [
        _rate(store, rid, gid, cat=c, scores={"fun": f}, note="n" if c % 2 else "")
        for c, f in enumerate([3, -3, 1, 2])
    ]
    made.append(_rate(store, rid2, gid2, scores={"difficulty": 2}))
    rows, cur = store.list_clue_ratings()
    assert [r.id for r in rows] == [m.id for m in reversed(made)] and cur is None
    assert [r.id for r in store.list_clue_ratings(game_id=gid2)[0]] == [made[4].id]
    assert len(store.list_clue_ratings(dimension="fun")[0]) == 4
    assert {r.scores["fun"] for r in store.list_clue_ratings(dimension="fun", min_score=2)[0]} == {
        2,
        3,
    }
    low = store.list_clue_ratings(dimension="fun", max_score=-1)[0]
    assert [r.scores["fun"] for r in low] == [-3]
    assert len(store.list_clue_ratings(has_note=True)[0]) == 2
    assert len(store.list_clue_ratings(has_note=False)[0]) == 3
    since = made[1].updated_at
    assert [r.id for r in store.list_clue_ratings(since=since)[0]] == [
        m.id for m in reversed(made[2:])
    ]
    assert store.count_clue_ratings(since=since) == 3 and store.count_clue_ratings() == 5
    with pytest.raises(RatingError):
        store.list_clue_ratings(min_score=1)
    with pytest.raises(RatingError):
        store.list_clue_ratings(cursor="garbage")
    # Paging walks everything once, newest first.
    seen: list[int] = []
    cursor: str | None = None
    while True:
        page, cursor = store.list_clue_ratings(limit=2, cursor=cursor)
        seen += [r.id for r in page]
        if cursor is None:
            break
    assert seen == [m.id for m in reversed(made)]


def test_cursor_handles_equal_timestamps(db: Path) -> None:
    store = GameStore(db, clock=lambda: 5.0)
    gid, rid = _run(store)
    ids = [_rate(store, rid, gid, cat=c).id for c in range(5)]
    seen: list[int] = []
    cursor: str | None = None
    while True:
        page, cursor = store.list_clue_ratings(limit=2, cursor=cursor)
        seen += [r.id for r in page]
        if cursor is None:
            break
    assert seen == list(reversed(ids))


# ---- taste profile ----------------------------------------------------------------------------


def test_profile_versions(store: GameStore) -> None:
    assert store.latest_taste_profile() is None and store.taste_profile_history() == []
    v1 = store.save_taste_profile("# v1", None)
    v2 = store.save_taste_profile("# v2", 123.5)
    assert v2.version == v1.version + 1
    latest = store.latest_taste_profile()
    assert latest == v2 and latest.refreshed_through == 123.5
    assert [p.body for p in store.taste_profile_history()] == ["# v2", "# v1"]
    assert len(store.taste_profile_history(limit=1)) == 1
    with pytest.raises(RatingError, match="40 KB"):
        store.save_taste_profile("x" * (40 * 1024 + 1), None)


# ---- export + restore -------------------------------------------------------------------------


def _fill(store: GameStore) -> None:
    gid, rid = _run(store)
    _rate(store, rid, gid, scores={"fun": 3}, note="great")
    _rate(store, rid, gid, rnd="final", scores={"difficulty": -1})
    store.set_rating_dimension("wordplay", low_label="flat", high_label="clever")
    store.hide_rating_dimension("obscurity")
    store.save_taste_profile("# v1", None)
    store.save_taste_profile("# v2", 99.0)


def test_export_includes_the_rating_tables(db: Path, store: GameStore) -> None:
    _fill(store)
    store.close()
    out = export_db(db)
    assert len(out["rating_dimensions"]) == 6
    hidden = [d["key"] for d in out["rating_dimensions"] if d["hidden_at"] is not None]
    assert hidden == ["obscurity"]
    assert [r["note"] for r in out["clue_ratings"]] == ["great", ""]
    assert out["clue_ratings"][0]["snapshot"]["clue"] == "Clue text"
    assert [p["body"] for p in out["taste_profile"]] == ["# v1", "# v2"]
    json.dumps(out)


def test_import_ratings_restores_and_is_idempotent(
    tmp_path: Path, db: Path, store: GameStore
) -> None:
    _fill(store)
    store.close()
    export = tmp_path / "export.json"
    export.write_text(json.dumps(export_db(db)))
    fresh = tmp_path / "fresh.db"
    GameStore(fresh).close()
    first = import_file(fresh, export)
    assert first == {"rating_dimensions": 6, "clue_ratings": 2, "taste_profile": 2}
    again = import_file(fresh, export)
    assert again["clue_ratings"] == 0 and again["taste_profile"] == 0
    s = GameStore(fresh)
    rows, _ = s.list_clue_ratings()
    assert len(rows) == 2 and all(r.run_id is None and r.game_id is None for r in rows)
    assert {r.note for r in rows} == {"great", ""}
    assert s.get_rating_dimension("obscurity").hidden
    assert s.get_rating_dimension("wordplay").high_label == "clever"
    assert [p.body for p in s.taste_profile_history()] == ["# v2", "# v1"]
    assert s.latest_taste_profile() is not None
    s.close()
    # Importing back into the source DB adds nothing either (dedupe ignores run/game ids).
    assert import_file(db, export)["clue_ratings"] == 0


def test_import_rejects_bad_data_atomically(tmp_path: Path) -> None:
    fresh = tmp_path / "fresh.db"
    GameStore(fresh).close()
    bad = tmp_path / "bad.json"
    good_rating = {
        "round": "single",
        "cat": 0,
        "row": 0,
        "snapshot": {"clue": "c"},
        "scores": {},
        "created_at": 1.0,
    }
    bad.write_text(json.dumps({"clue_ratings": [good_rating, {"round": "nope"}]}))
    with pytest.raises(RatingError):
        import_file(fresh, bad)
    assert GameStore(fresh).count_clue_ratings() == 0


def test_import_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAD_XIX_DB", str(tmp_path / "missing.db"))
    with pytest.raises(SystemExit, match="no database"):
        import_main(["x.json"])
    with pytest.raises(SystemExit, match="usage"):
        import_main([])


def test_dimension_labels_are_unique(store: GameStore) -> None:
    dims = store.list_rating_dimensions()
    first, second = dims[0], dims[2]
    with pytest.raises(RatingError, match="already has the label"):
        store.set_rating_dimension(first.key, label=second.label.upper())
    with pytest.raises(RatingError, match="already has the label"):
        store.set_rating_dimension("brand_new", label=second.label, low_label="a", high_label="b")
    store.hide_rating_dimension(second.key)  # hidden ones still hold their label
    with pytest.raises(RatingError):
        store.set_rating_dimension(first.key, label=second.label)
    # Re-saving a dimension's own label is fine.
    assert store.set_rating_dimension(first.key, label=first.label).label == first.label
