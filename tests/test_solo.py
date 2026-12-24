"""Solitaire engine (mad_xix.solo): deadline timers, self-grading, DDs, Final, undo, privacy."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from mad_xix.content import NUM_CATEGORIES, NUM_ROWS, Game
from mad_xix.engine import GameError
from mad_xix.solo import (
    SoloBuzz,
    SoloPhase,
    SoloRun,
    reading_seconds,
    solo_settings_from,
    validate_solo_settings,
)
from tests.helpers import DOUBLE_DDS, SINGLE_DD, make_game


class FakeClock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def run(clock: FakeClock) -> SoloRun:
    return SoloRun.new(make_game(), now=clock, rng=random.Random(3))


def board(run: SoloRun) -> SoloRun:
    run.reveal_all_categories()
    return run


def reading_time(run: SoloRun, cat: int, row: int) -> float:
    rid = run.state.round
    assert rid != "final"
    return reading_seconds(run.game.round(rid).clue(cat, row).clue, 15)


def open_buzzers(run: SoloRun, clock: FakeClock, cat: int = 0, row: int = 0) -> None:
    run.pick(run.state.round, cat, row)
    assert run.state.phase == SoloPhase.READING
    clock.advance(reading_time(run, cat, row))
    run.settle()
    assert run.state.phase == SoloPhase.OPEN


def play(run: SoloRun, clock: FakeClock, cat: int, row: int, correct: bool | None) -> None:
    """Play one regular clue: buzz + grade, or let the window run out (``correct`` None)."""
    open_buzzers(run, clock, cat, row)
    if correct is None:
        clock.advance(10)
        run.settle()
    else:
        assert run.buzz() == SoloBuzz.WON
        run.reveal()
        run.grade(correct)
    run.back_to_board()


def regular_cells(rid: str) -> list[tuple[int, int]]:
    dds = {SINGLE_DD} if rid == "single" else set(DOUBLE_DDS)
    return [(c, r) for c in range(NUM_CATEGORIES) for r in range(NUM_ROWS) if (c, r) not in dds]


# ---- reveal ---------------------------------------------------------------------------------


def test_reveal_gates_picking_and_shows_titles_one_by_one(run: SoloRun) -> None:
    assert run.state.phase == SoloPhase.REVEAL
    with pytest.raises(GameError, match="reveal the categories"):
        run.pick("single", 0, 0)
    v = run.view()
    assert [c["title"] for c in v["board"]["categories"]] == [None] * 6
    assert v["reveal"]["last"] is None and v["reveal"]["next"] == 0
    run.reveal_category()
    v = run.view()
    assert v["board"]["categories"][0]["title"] == "single cat 0"
    assert v["board"]["categories"][1]["title"] is None
    assert v["reveal"]["last_title"] == "single cat 0"
    assert v["reveal"]["intro"] == "SECRET-INTRO single 0"
    assert "SECRET-INTRO single 1" not in json.dumps(v)  # hidden category's intro never shows
    for _ in range(5):
        run.reveal_category()
    assert run.state.phase == SoloPhase.BOARD
    with pytest.raises(GameError):
        run.reveal_category()
    # Card stays until the round's first pick.
    assert run.view()["reveal"]["last_title"] == "single cat 5"
    run.pick("single", 0, 0)
    assert run.view()["reveal"] is None


def test_reveal_all(run: SoloRun) -> None:
    run.reveal_category()
    run.reveal_all_categories()
    assert run.state.phase == SoloPhase.BOARD
    assert run.state.categories_revealed == 6


# ---- regular clue timing ----------------------------------------------------------------------


def test_reading_time_formula_with_floor() -> None:
    assert reading_seconds("", 15) == 2.0
    assert reading_seconds("x" * 10, 15) == 2.0  # 1 + 0.67 < 2
    assert reading_seconds("x" * 45, 15) == 4.0
    assert reading_seconds("x" * 60, 30) == 3.0


def test_reading_then_open_then_unanswered(run: SoloRun, clock: FakeClock) -> None:
    board(run).pick("single", 0, 0)
    v = run.view()
    assert v["timer"]["kind"] == "reading"
    assert v["current"]["clue"] == "single clue 0/0"
    dur = reading_time(run, 0, 0)
    assert v["timer"]["duration"] == pytest.approx(dur)
    clock.advance(dur - 0.01)
    run.settle()
    assert run.state.phase == SoloPhase.READING
    clock.advance(0.01)
    run.settle()
    assert run.state.phase == SoloPhase.OPEN
    assert run.view()["timer"]["kind"] == "buzz_window"
    clock.advance(10)
    assert run.settle() is True
    assert run.state.phase == SoloPhase.REVEALED
    v = run.view()
    assert v["current"]["outcome"] == "unanswered"
    assert v["current"]["response"] == "SECRET-RESPONSE single 0/0"
    assert v["score"] == 0
    with pytest.raises(GameError):
        run.grade(True)
    run.back_to_board()
    assert run.view()["board"]["categories"][0]["cells"][0] == {
        "value": 200,
        "played": True,
        "outcome": "unanswered",
    }


def test_settle_after_long_gap_applies_deadlines_in_order(run: SoloRun, clock: FakeClock) -> None:
    board(run).pick("single", 0, 0)
    dur = reading_time(run, 0, 0)
    clock.advance(dur + 9.5)  # window started at the reading deadline, not at "now"
    run.settle()
    assert run.state.phase == SoloPhase.OPEN
    assert run.view()["timer"]["remaining"] == pytest.approx(0.5)
    clock.advance(3600)
    assert run.buzz() == SoloBuzz.TOO_LATE  # settled first: the window had closed
    assert run.state.current is not None and run.state.current.outcome == "unanswered"


def test_early_buzz_lockout_delays_buzzing(run: SoloRun, clock: FakeClock) -> None:
    board(run).pick("single", 1, 1)
    dur = reading_time(run, 1, 1)
    clock.advance(dur - 0.5)
    assert run.buzz() == SoloBuzz.EARLY
    assert run.view()["buzz_locked_until"] == pytest.approx(clock.t + 1.0)
    assert run.buzz() == SoloBuzz.LOCKED_OUT
    clock.advance(0.5)  # buzzers open on schedule, lockout still running
    assert run.buzz() == SoloBuzz.LOCKED_OUT
    assert run.state.phase == SoloPhase.OPEN
    clock.advance(0.5)
    assert run.buzz() == SoloBuzz.WON
    assert run.state.phase == SoloPhase.ANSWERING


def test_early_lockout_setting(clock: FakeClock) -> None:
    run = SoloRun.new(make_game(), settings={"early_lockout": 2.5}, now=clock)
    board(run).pick("single", 0, 0)
    assert run.buzz() == SoloBuzz.EARLY
    assert run.state.buzz_locked_until == pytest.approx(clock.t + 2.5)


def test_answer_clock_expiry_is_still_gradeable(run: SoloRun, clock: FakeClock) -> None:
    open_buzzers(board(run), clock, 2, 2)
    clock.advance(4)
    run.buzz()
    v = run.view()
    assert v["timer"]["kind"] == "answer"
    assert v["timer"]["deadline"] == pytest.approx(clock.t + 10)
    assert v["current"]["response"] is None
    clock.advance(30)
    run.settle()
    assert run.state.phase == SoloPhase.ANSWERING
    assert run.view()["times_up"] is True
    run.reveal()
    run.grade(True)
    assert run.score == 600


def test_right_and_wrong_scoring(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 1, True)
    assert run.score == 400
    play(run, clock, 1, 4, False)
    assert run.score == -600
    play(run, clock, 2, 0, None)
    assert run.score == -600
    assert run.counts() == {"right": 1, "wrong": 1, "unanswered": 1}


def test_grading_rules(run: SoloRun, clock: FakeClock) -> None:
    open_buzzers(board(run), clock)
    with pytest.raises(GameError):
        run.grade(True)  # not revealed yet
    run.buzz()
    with pytest.raises(GameError):
        run.back_to_board()
    run.reveal()
    with pytest.raises(GameError, match="grade it first"):
        run.back_to_board()
    run.grade(False)
    with pytest.raises(GameError, match="already graded"):
        run.grade(True)
    with pytest.raises(GameError):
        run.pick("single", 1, 0)
    run.back_to_board()
    with pytest.raises(GameError, match="already been played"):
        run.pick("single", 0, 0)
    with pytest.raises(GameError):
        run.pick("double", 1, 0)
    with pytest.raises(GameError):
        run.pick("single", 6, 0)


# ---- Daily Double ---------------------------------------------------------------------------


def test_daily_double_wager_bounds_and_scoring(run: SoloRun, clock: FakeClock) -> None:
    board(run).pick("single", *SINGLE_DD)
    assert run.state.phase == SoloPhase.DD_WAGER
    v = run.view()
    assert v["current"]["daily_double"] is True
    assert v["current"]["clue"] is None  # wager before the clue
    assert v["wager"] == {"min": 5, "max": 1000}
    for bad in (4, 1001):
        with pytest.raises(GameError):
            run.set_wager(bad)
    run.set_wager(1000)
    assert run.state.phase == SoloPhase.DD_ANSWERING
    v = run.view()
    assert v["timer"]["kind"] == "answer" and v["current"]["clue"] is not None
    with pytest.raises(GameError):
        run.buzz()
    run.reveal()
    run.grade(False)
    assert run.score == -1000
    run.back_to_board()


def test_dd_max_is_score_when_higher(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    for cat in range(5):
        play(run, clock, cat, 4, True)  # +5,000
    run.pick("single", *SINGLE_DD)
    assert run.view()["wager"] == {"min": 5, "max": 5000}


def test_dd_placement_resolved_once_and_survives_restore(clock: FakeClock) -> None:
    g = make_game()
    for cat in g.double.categories:
        for c in cat.clues:
            c.daily_double = False  # random placement
    run = SoloRun(g, now=clock, rng=random.Random(11))
    run.end_round()
    run.reveal_all_categories()
    run.pick("double", 0, 0)  # first pick resolves the round's placement
    dds = list(run.state.daily_doubles["double"])
    assert len(dds) == 2 and len({k.split(":")[1] for k in dds}) == 2
    restored = SoloRun.restore(g, run.snapshot(), now=clock, rng=random.Random(99))
    assert restored.state.daily_doubles["double"] == dds


def test_dd_placement_with_no_flags_in_either_round(clock: FakeClock) -> None:
    g = make_game()
    for rid in ("single", "double"):
        for cat in g.round(rid).categories:
            for c in cat.clues:
                c.daily_double = False
    assert g.validate() == []  # unflagged DDs are only a warning
    run = SoloRun(g, now=clock, rng=random.Random(5))
    run.reveal_all_categories()
    run.pick("single", 0, 0)  # first pick resolves the placement, whatever the cell
    assert len(run.state.daily_doubles["single"]) == 1
    run = SoloRun(g, now=clock, rng=random.Random(5))
    run.end_round()
    run.reveal_all_categories()
    run.pick("double", 0, 0)
    dds = run.state.daily_doubles["double"]
    assert len(dds) == 2 and len({k.split(":")[1] for k in dds}) == 2


# ---- rounds + Final -----------------------------------------------------------------------


def test_cleared_board_advances_and_end_round(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    for cat, row in regular_cells("single"):
        play(run, clock, cat, row, None)
    run.pick("single", *SINGLE_DD)
    run.set_wager(5)
    run.reveal()
    run.grade(True)
    run.back_to_board()
    assert run.state.round == "double"
    assert run.state.phase == SoloPhase.REVEAL
    assert run.view()["board"]["categories"][0]["title"] is None
    run.end_round()  # allowed during the reveal too
    assert run.state.round == "final"
    assert run.state.phase == SoloPhase.FINAL_WAGER


def test_final_flow_and_results(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 4, True)  # +1,000
    run.end_round()
    run.end_round()
    v = run.view()
    assert v["final"]["category"] == "Final Category"
    assert v["final"]["clue"] is None
    assert v["wager"] == {"min": 0, "max": 1000}
    with pytest.raises(GameError):
        run.set_wager(1001)
    with pytest.raises(GameError):
        run.set_wager(-1)
    run.set_wager(600)
    v = run.view()
    assert v["final"]["clue"] == "Final clue text"
    assert v["timer"]["kind"] == "final" and v["timer"]["duration"] == 60
    clock.advance(61)
    run.settle()
    assert run.state.phase == SoloPhase.FINAL_ANSWERING and run.state.times_up
    run.reveal()
    v = run.view()
    assert v["final"]["response"] == "SECRET-FINAL-RESPONSE"
    assert v["final"]["note"] == "SECRET-FN-NOTE"
    run.grade(True)
    assert run.finished
    assert run.view()["results"] == {"score": 1600, "right": 2, "wrong": 0, "unanswered": 0}
    with pytest.raises(GameError):
        run.end_round()


def test_final_at_or_below_zero_wagers_only_zero(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 0, False)
    run.end_round()
    run.end_round()
    assert run.view()["wager"] == {"min": 0, "max": 0}
    with pytest.raises(GameError):
        run.set_wager(5)
    run.set_wager(0)
    run.reveal()
    run.grade(False)
    assert run.view()["results"] == {"score": -200, "right": 0, "wrong": 2, "unanswered": 0}


# ---- skip to answer -------------------------------------------------------------------------


def _assert_skipped(run: SoloRun) -> None:
    s = run.state
    assert s.phase == SoloPhase.REVEALED
    assert s.timer is None and s.buzz_locked_until is None
    assert s.current is not None and s.current.outcome == "unanswered"
    v = run.view()
    assert v["current"]["outcome"] == "unanswered" and v["timer"] is None
    assert v["current"]["response"] == "SECRET-RESPONSE single 0/0"
    assert v["current"]["note"] == "SECRET-NOTE single 0/0"
    assert v["score"] == 0 and not v["can_undo"]
    with pytest.raises(GameError):
        run.grade(True)
    run.back_to_board()
    assert run.view()["board"]["categories"][0]["cells"][0] == {
        "value": 200,
        "played": True,
        "outcome": "unanswered",
    }
    assert run.counts()["unanswered"] == 1


def test_skip_from_reading_is_an_unanswered_clue(run: SoloRun, clock: FakeClock) -> None:
    board(run).pick("single", 0, 0)
    run.buzz()  # an early-buzz lockout is cleared too
    assert run.state.buzz_locked_until is not None
    run.apply({"type": "skip"})
    _assert_skipped(run)


def test_skip_from_open_matches_the_buzz_window_running_out(run: SoloRun, clock: FakeClock) -> None:
    other = SoloRun.new(make_game(), now=clock, rng=random.Random(3))
    open_buzzers(board(run), clock)
    open_buzzers(board(other), clock)
    run.skip()
    clock.advance(10)
    other.settle()
    assert run.snapshot() == other.snapshot()
    assert run.buzz() == SoloBuzz.TOO_LATE  # a late buzz after a skip is "too late"
    _assert_skipped(run)


def test_skip_refused_outside_reading_and_open(run: SoloRun, clock: FakeClock) -> None:
    def refused() -> None:
        before = run.snapshot()
        with pytest.raises(GameError, match="nothing to skip"):
            run.skip()
        assert run.snapshot() == before

    refused()  # reveal
    board(run)
    refused()  # board
    open_buzzers(run, clock)
    run.buzz()
    refused()  # answering
    run.reveal()
    refused()  # revealed
    run.grade(True)
    run.back_to_board()
    run.pick("single", *SINGLE_DD)
    refused()  # dd_wager
    run.set_wager(5)
    refused()  # dd_answering
    run.reveal()
    run.grade(True)
    run.back_to_board()
    run.end_round()
    run.end_round()
    refused()  # final_wager
    run.set_wager(0)
    refused()  # final_answering


def test_undo_after_skip_reverses_the_grade_before_it(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 1, True)  # +400
    open_buzzers(run, clock, 0, 0)
    run.skip()
    assert run.score == 400 and run.can_undo
    run.undo()  # the skip has no grade: the undo takes back the earlier Right
    assert run.score == 0 and not run.can_undo
    assert run.state.phase == SoloPhase.REVEALED
    assert run.state.current is not None and run.state.current.outcome == "unanswered"
    run.back_to_board()  # the skipped clue still ends normally
    cells = run.view()["board"]["categories"][0]["cells"]
    assert cells[0]["outcome"] == "unanswered" and cells[1]["outcome"] is None


# ---- undo -------------------------------------------------------------------------------------


def test_undo_on_same_clue_returns_to_ungraded(run: SoloRun, clock: FakeClock) -> None:
    with pytest.raises(GameError):
        run.undo()
    open_buzzers(board(run), clock)
    run.buzz()
    run.reveal()
    run.grade(True)
    assert run.can_undo
    run.undo()
    assert run.score == 0
    assert run.state.phase == SoloPhase.REVEALED
    assert run.state.current is not None and run.state.current.outcome is None
    run.grade(False)
    assert run.score == -200


def test_undo_after_back_to_board_reverts_score_and_outcome_only(
    run: SoloRun, clock: FakeClock
) -> None:
    board(run)
    play(run, clock, 0, 0, True)
    play(run, clock, 0, 1, False)
    assert run.score == -200
    run.undo()
    assert run.score == 200
    cell = run.view()["board"]["categories"][0]["cells"][1]
    assert cell == {"value": 400, "played": True, "outcome": None}
    assert run.state.phase == SoloPhase.BOARD
    run.undo()  # walks further back
    assert run.score == 0
    assert not run.can_undo


def test_undo_from_results_reopens_final(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 4, True)
    run.end_round()
    run.end_round()
    run.set_wager(1000)
    run.reveal()
    run.grade(True)
    assert run.finished and run.score == 2000
    run.undo()
    assert not run.finished
    assert run.state.phase == SoloPhase.FINAL_REVEALED
    assert run.score == 1000
    assert run.view()["results"] is None
    run.grade(False)
    assert run.score == 0


def test_undo_reclamps_final_wager(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 4, True)
    run.end_round()
    run.end_round()
    run.set_wager(1000)
    run.undo()  # the $1,000 grade from Single: score back to 0
    assert run.state.final_wager == 0


# ---- persistence + content ------------------------------------------------------------------


def test_snapshot_round_trip_mid_clue(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 0, True)
    run.pick("single", 1, 0)
    run.buzz()  # early
    snap = run.snapshot()
    assert json.loads(json.dumps(snap)) == snap
    restored = SoloRun.restore(run.game, snap, now=clock)
    assert restored.snapshot() == snap
    assert restored.view() == run.view()
    clock.advance(30)
    restored.settle()
    assert restored.state.phase == SoloPhase.REVEALED  # deadlines resolve on resume


def test_restore_tolerates_missing_and_bad_fields(clock: FakeClock) -> None:
    g = make_game()
    assert SoloRun.restore(g, {}, now=clock).state.phase == SoloPhase.REVEAL
    junk: dict[str, Any] = {
        "phase": "nope",
        "round": "double",
        "score": "lots",
        "played": {"double:0:0": {"outcome": "maybe"}, "double:0:1": {"outcome": "correct"}},
        "categories_revealed": 99,
        "current": {"round": "single", "cat": 0, "row": 0},
        "undo": [{"key": "x"}, {"key": "double:0:1", "delta": 400, "outcome": "correct"}],
        "extra": 1,
    }
    r = SoloRun.restore(g, junk, now=clock)
    assert r.state.round == "double" and r.state.phase == SoloPhase.BOARD
    assert r.score == 0 and r.state.current is None
    assert list(r.state.played) == ["double:0:1"]
    assert len(r.state.undo) == 1
    # A clue phase without a timer can't hang: it resolves as unanswered.
    cur = {"round": "single", "cat": 1, "row": 1, "revealed": False}
    stuck = {"phase": "open", "categories_revealed": 6, "current": cur}
    r = SoloRun.restore(g, stuck, now=clock)
    assert r.state.phase == SoloPhase.REVEALED
    r.back_to_board()


def test_mid_run_content_edit_changes_only_text(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 0, True)
    edited = Game.from_dict(run.game.to_dict())
    edited.single.categories[0].title = "Renamed"
    edited.single.categories[1].clues[0].clue = "New clue text"
    run.set_content(edited)
    run.pick("single", 1, 0)
    v = run.view()
    assert v["board"]["categories"][0]["title"] == "Renamed"
    assert v["current"]["clue"] == "New clue text"
    assert run.score == 200


def test_new_refuses_unready_game(clock: FakeClock) -> None:
    with pytest.raises(GameError, match="isn't ready"):
        SoloRun.new(Game(), now=clock)


def test_apply_routes_and_validates(run: SoloRun, clock: FakeClock) -> None:
    run.apply({"type": "reveal_all_categories"})
    run.apply({"type": "pick", "round": "single", "category": 0, "row": 0})
    clock.advance(30)
    assert run.apply({"type": "buzz"}) == SoloBuzz.TOO_LATE
    for bad in (
        {"type": "nope"},
        {"type": "grade", "correct": "yes"},
        {"type": "set_wager", "amount": "5"},
        {"type": "pick", "round": "single"},
    ):
        before = run.snapshot()
        with pytest.raises(GameError):
            run.apply(bad)
        assert run.snapshot() == before


def test_settings_validation() -> None:
    s = solo_settings_from({"reading_speed": 20, "buzz_window": 2, "early_lockout": 0.3, "x": 1})
    assert s == {
        "reading_speed": 20,
        "buzz_window": 10,
        "answer": 10,
        "early_lockout": 1.0,
        "final": 60,
    }
    assert solo_settings_from(None)["final"] == 60
    assert validate_solo_settings({"final": 17})["final"] == 17
    for bad in ({"final": 200}, {"early_lockout": 0.3}, {"nope": 1}, {"answer": True}):
        with pytest.raises(GameError):
            validate_solo_settings(bad)


def test_reading_speed_setting_drives_reading_time(clock: FakeClock) -> None:
    g = make_game()
    g.single.categories[0].clues[0].clue = "x" * 90
    run = SoloRun.new(g, settings={"reading_speed": 30}, now=clock)
    run.reveal_all_categories()
    run.pick("single", 0, 0)
    assert run.view()["timer"]["duration"] == pytest.approx(4.0)


# ---- privacy --------------------------------------------------------------------------------


def _secrets(v: dict[str, Any]) -> set[str]:
    text = json.dumps(v)
    return {w for w in ("SECRET-RESPONSE", "SECRET-NOTE", "SECRET-FINAL", "SECRET-FN") if w in text}


def test_no_response_or_note_before_its_reveal_in_any_phase(clock: FakeClock) -> None:
    run = SoloRun.new(make_game(), now=clock, rng=random.Random(5))
    seen: list[tuple[str, set[str]]] = []

    def check(expect: set[str] | None = None) -> None:
        v = run.view()
        found = _secrets(v)
        seen.append((v["phase"], found))
        assert found == (expect or set()), v["phase"]
        assert "SECRET-TB" not in json.dumps(v)  # no tiebreaker in solo

    check()
    run.reveal_category()
    check()
    run.reveal_all_categories()
    check()
    # Regular clue through every phase.
    run.pick("single", 0, 0)
    check()
    run.buzz()
    check()
    clock.advance(reading_time(run, 0, 0))
    run.settle()
    check()
    run.buzz()
    check()
    clock.advance(20)
    run.settle()
    check()
    run.reveal()
    check({"SECRET-RESPONSE", "SECRET-NOTE"})
    run.grade(True)
    run.back_to_board()
    check()  # back on the board: the revealed response is gone from the view
    # DD.
    run.pick("single", *SINGLE_DD)
    check()
    run.set_wager(5)
    check()
    run.reveal()
    check({"SECRET-RESPONSE", "SECRET-NOTE"})
    run.grade(True)
    run.back_to_board()
    run.end_round()
    check()
    run.end_round()
    check()
    run.set_wager(0)
    check()
    run.reveal()
    check({"SECRET-FINAL", "SECRET-FN"})
    run.grade(True)
    check({"SECRET-FINAL", "SECRET-FN"})
    assert {p for p, _ in seen} >= {
        "reveal",
        "board",
        "reading",
        "open",
        "answering",
        "revealed",
        "dd_wager",
        "dd_answering",
        "final_wager",
        "final_answering",
        "final_revealed",
        "finished",
    }


def test_full_run_end_to_end(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    for i, (cat, row) in enumerate(regular_cells("single")):
        play(run, clock, cat, row, [True, False, None][i % 3])
    run.pick("single", *SINGLE_DD)
    run.set_wager(5)
    run.reveal()
    run.grade(True)
    run.back_to_board()
    assert run.state.round == "double"
    run.reveal_all_categories()
    for cat, row in regular_cells("double"):
        play(run, clock, cat, row, True)
    for cat, row in DOUBLE_DDS:
        run.pick("double", cat, row)
        run.set_wager(5)
        run.reveal()
        run.grade(True)
        run.back_to_board()
    assert run.state.round == "final"
    run.set_wager(0)
    run.reveal()
    run.grade(True)
    counts = run.view()["results"]
    assert counts["right"] + counts["wrong"] + counts["unanswered"] == 61


# ---- snapshot repair (hand-edited / corrupt snapshots never get stuck) ------------------------


def drive_to_end(run: SoloRun, clock: FakeClock) -> None:
    """Play whatever is up with the natural action until the run finishes; fails if stuck."""
    for _ in range(300):
        clock.advance(1000)
        run.settle()
        run.view()
        p = run.state.phase
        if p == SoloPhase.FINISHED:
            return
        if p == SoloPhase.REVEAL:
            run.reveal_all_categories()
        elif p == SoloPhase.BOARD:
            run.end_round()
        elif p in (SoloPhase.ANSWERING, SoloPhase.DD_ANSWERING, SoloPhase.FINAL_ANSWERING):
            run.reveal()
        elif p == SoloPhase.DD_WAGER:
            run.set_wager(5)
        elif p == SoloPhase.FINAL_WAGER:
            run.set_wager(0)
        elif p == SoloPhase.REVEALED:
            cur = run.state.current
            assert cur is not None
            if cur.outcome is None:
                run.grade(True)
            run.back_to_board()
        elif p == SoloPhase.FINAL_REVEALED:
            run.grade(True)
        else:  # reading / open: the clock advance above must move it on
            raise AssertionError(f"stuck in {p}")
    raise AssertionError("run never finished")


def test_repair_reading_with_answer_timer(clock: FakeClock) -> None:
    snap = {
        "round": "single",
        "phase": "reading",
        "categories_revealed": 6,
        "current": {"round": "single", "cat": 0, "row": 0},
        "timer": {"kind": "answer", "deadline": clock.t - 5, "duration": 10},
    }
    run = SoloRun.restore(make_game(), snap, now=clock)
    run.settle()
    assert run.state.phase == SoloPhase.REVEALED  # no reading clock: resolves as unanswered
    run.back_to_board()
    drive_to_end(run, clock)


def test_repair_final_answering_with_reading_timer(clock: FakeClock) -> None:
    snap = {
        "round": "final",
        "phase": "final_answering",
        "final_wager": 0,
        "timer": {"kind": "reading", "deadline": clock.t - 5, "duration": 3},
    }
    run = SoloRun.restore(make_game(), snap, now=clock)
    run.settle()
    run.view()
    assert run.state.phase == SoloPhase.FINAL_ANSWERING and run.state.times_up
    drive_to_end(run, clock)


@pytest.mark.parametrize("round_name", ["single", "final"])
@pytest.mark.parametrize("phase", [str(p) for p in SoloPhase])
@pytest.mark.parametrize("kind", [None, "reading", "buzz_window", "answer", "final"])
@pytest.mark.parametrize("dd", [False, True])
def test_repair_sweep_never_raises_or_sticks(
    clock: FakeClock, round_name: str, phase: str, kind: str | None, dd: bool
) -> None:
    for past in (True, False):
        for outcome in (None, "correct"):
            snap: dict[str, Any] = {
                "round": round_name,
                "phase": phase,
                "categories_revealed": 6,
                "current": {
                    "round": "single",
                    "cat": 1,
                    "row": 2,
                    "daily_double": dd,
                    "outcome": outcome,
                    "buzz_ms": 900 if outcome else "x",
                },
                "played": {"single:1:2": {"outcome": outcome, "copy": {"clue": 7}}},
                "final_wager": 0 if outcome else None,
                "final_outcome": outcome,
                "final_copy": {"response": "stale"} if outcome else None,
                "buzz_locked_until": clock.t + 0.5,
            }
            if kind is not None:
                deadline = clock.t - 1 if past else clock.t + 5
                snap["timer"] = {"kind": kind, "deadline": deadline, "duration": 5}
            run = SoloRun.restore(make_game(), snap, now=clock, rng=random.Random(1))
            run.settle()
            run.view()
            drive_to_end(run, clock)
            # A cell has a rating record iff it was shown (copy or outcome); never otherwise.
            for key, cell in run.state.played.items():
                rid, c, r = key.split(":")
                rec = run.revealed_clue(rid, int(c), int(r))  # type: ignore[arg-type]
                shown = cell.copy is not None or cell.outcome is not None
                assert (rec is not None) == shown, key
                assert rec is None or rec["clue"], key
            assert run.revealed_clue("final", 0, 0) is not None


# ---- revealed-clue copy + buzz timing (Z91-1060, for clue ratings) ----------------------------

DD_KEY = f"single:{SINGLE_DD[0]}:{SINGLE_DD[1]}"


def test_buzz_ms_on_winning_buzz_survives_round_trip(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    open_buzzers(run, clock, 0, 0)
    clock.advance(1.25)
    assert run.buzz() == SoloBuzz.WON
    assert run.state.current is not None and run.state.current.buzz_ms == 1250
    run.reveal()
    run.grade(True)
    run.back_to_board()
    snap = run.snapshot()
    assert snap["played"]["single:0:0"]["buzz_ms"] == 1250
    restored = SoloRun.restore(run.game, json.loads(json.dumps(snap)), now=clock)
    rec = restored.revealed_clue("single", 0, 0)
    assert rec is not None and rec["buzz_ms"] == 1250 and rec["outcome"] == "correct"


def test_buzz_ms_null_for_no_buzz_skip_dd_and_final(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    play(run, clock, 0, 0, None)  # buzz window ran out
    run.pick("single", 1, 0)
    run.skip()
    run.back_to_board()
    run.pick("single", *SINGLE_DD)
    run.set_wager(50)
    run.reveal()
    run.grade(False)
    run.back_to_board()
    for cat, row in ((0, 0), (1, 0), SINGLE_DD):
        rec = run.revealed_clue("single", cat, row)
        assert rec is not None and rec["buzz_ms"] is None
    dd = run.revealed_clue("single", *SINGLE_DD)
    assert dd is not None and dd["daily_double"] and dd["wager"] == 50
    assert run.revealed_clue("single", 1, 0)["outcome"] == "unanswered"  # type: ignore[index]
    run.end_round()
    run.end_round()
    run.set_wager(0)
    assert run.revealed_clue("final", 0, 0) is None  # not revealed yet
    run.reveal()
    fin = run.revealed_clue("final", 0, 0)
    assert fin is not None and fin["buzz_ms"] is None and fin["value"] is None
    assert fin["response"] == "SECRET-FINAL-RESPONSE" and fin["note"] == "SECRET-FN-NOTE"


def test_reveal_copies_the_clue_and_later_edits_dont_change_it(
    run: SoloRun, clock: FakeClock
) -> None:
    board(run)
    open_buzzers(run, clock, 0, 0)
    assert run.revealed_clue("single", 0, 0) is None  # picked, not revealed
    assert run.snapshot()["played"]["single:0:0"]["copy"] is None
    run.buzz()
    run.reveal()
    rec = run.revealed_clue("single", 0, 0)
    assert rec is not None
    want = run.game.single.categories[0]
    assert rec["category_title"] == want.title and rec["category_intro"] == want.intro
    assert rec["clue"] == want.clues[0].clue and rec["response"] == "SECRET-RESPONSE single 0/0"
    assert rec["note"] == "SECRET-NOTE single 0/0" and rec["value"] == 200
    run.grade(True)
    run.back_to_board()
    edited = Game.from_dict(run.game.to_dict())
    edited.single.categories[0].title = "Renamed"
    edited.single.categories[0].clues[0].response = "Changed"
    run.set_content(edited)
    rec = run.revealed_clue("single", 0, 0)
    assert rec is not None and rec["category_title"] == want.title
    assert rec["response"] == "SECRET-RESPONSE single 0/0"
    run.undo()  # undo after leaving keeps the copy
    rec = run.revealed_clue("single", 0, 0)
    assert rec is not None and rec["outcome"] is None and rec["response"].startswith("SECRET")
    assert run.revealed_clue("single", 3, 3) is None  # never picked
    # Skip and the buzz window running out copy too.
    run.pick("single", 1, 0)
    run.skip()
    assert run.snapshot()["played"]["single:1:0"]["copy"]["response"] == (
        "SECRET-RESPONSE single 1/0"
    )
    run.back_to_board()
    play(run, clock, 2, 0, None)
    assert run.snapshot()["played"]["single:2:0"]["copy"] is not None


def test_final_copy_survives_edits_and_undo(run: SoloRun, clock: FakeClock) -> None:
    board(run)
    run.end_round()
    run.end_round()
    run.set_wager(0)
    assert run.snapshot()["final_copy"] is None
    run.reveal()
    run.grade(True)
    edited = Game.from_dict(run.game.to_dict())
    edited.final.response = "Changed"
    run.set_content(edited)
    run.undo()
    fin = run.revealed_clue("final", 0, 0)
    assert fin is not None and fin["response"] == "SECRET-FINAL-RESPONSE"


def test_old_snapshot_without_copy_falls_back_to_live_content(clock: FakeClock) -> None:
    g = make_game()
    old = {
        "round": "single",
        "phase": "board",
        "categories_revealed": 6,
        "daily_doubles": {"single": [DD_KEY]},
        "played": {
            "single:0:0": {"outcome": "correct", "delta": 200},
            DD_KEY: {"outcome": "wrong", "delta": -300},
        },
        "score": -100,
    }
    run = SoloRun.restore(g, old, now=clock)
    rec = run.revealed_clue("single", 0, 0)
    assert rec is not None and rec["response"] == "SECRET-RESPONSE single 0/0"
    assert rec["buzz_ms"] is None
    dd = run.revealed_clue("single", *SINGLE_DD)
    assert dd is not None and dd["wager"] == 300  # from the graded delta
    # Junk in the new fields loads as None.
    junk = dict(old, played={"single:0:0": {"outcome": "correct", "copy": 5, "buzz_ms": -2}})
    run = SoloRun.restore(g, junk, now=clock)
    cell = run.state.played["single:0:0"]
    assert cell.copy is None and cell.buzz_ms is None and cell.outcome == "correct"


def test_copy_never_in_view_and_not_taken_before_reveal(clock: FakeClock) -> None:
    run = SoloRun.new(make_game(), now=clock, rng=random.Random(5))
    run.reveal_all_categories()
    run.pick("single", 0, 0)
    snap = json.dumps(run.snapshot())
    assert "SECRET-RESPONSE" not in snap and "SECRET-NOTE" not in snap
    run.skip()
    run.back_to_board()
    assert "SECRET-RESPONSE single 0/0" in json.dumps(run.snapshot())
    assert not _secrets(run.view())  # the copy stays in the snapshot only
    run.pick("single", *SINGLE_DD)
    run.set_wager(5)
    snap = json.dumps(run.snapshot())
    assert f"SECRET-RESPONSE single {SINGLE_DD[0]}/{SINGLE_DD[1]}" not in snap
    # A hand-edited snapshot with a copy on an unrevealed clue drops it.
    raw = run.snapshot()
    raw["played"][DD_KEY]["copy"] = {"response": "SECRET-RESPONSE x"}
    restored = SoloRun.restore(run.game, raw, now=clock)
    assert restored.state.played[DD_KEY].copy is None
    assert restored.revealed_clue("single", *SINGLE_DD) is None


def test_clue_ended_on_load_by_repair_is_copied(clock: FakeClock) -> None:
    g = make_game()
    cur = {"round": "single", "cat": 1, "row": 1, "revealed": False}
    stuck = {"phase": "open", "categories_revealed": 6, "current": cur}  # no timer
    run = SoloRun.restore(g, stuck, now=clock)
    assert run.state.phase == SoloPhase.REVEALED
    cell = run.state.played["single:1:1"]
    assert cell.copy is not None and cell.copy.response == "SECRET-RESPONSE single 1/1"
    edited = Game.from_dict(g.to_dict())
    edited.single.categories[1].clues[1].response = "Changed"
    run.set_content(edited)
    rec = run.revealed_clue("single", 1, 1)
    assert rec is not None and rec["response"] == "SECRET-RESPONSE single 1/1"


def test_picked_clue_dropped_by_repair_is_not_revealed(clock: FakeClock) -> None:
    # A clue phase whose current clue is from another round: _repair drops it to the board,
    # leaving a picked, never-revealed cell in ``played``.
    snap = {
        "round": "double",
        "phase": "answering",
        "categories_revealed": 6,
        "current": {"round": "single", "cat": 2, "row": 2},
        "played": {"double:2:2": {"outcome": None}},
    }
    run = SoloRun.restore(make_game(), snap, now=clock)
    assert run.state.phase == SoloPhase.BOARD and "double:2:2" in run.state.played
    assert run.revealed_clue("double", 2, 2) is None
    assert "SECRET-RESPONSE" not in json.dumps(run.snapshot())
