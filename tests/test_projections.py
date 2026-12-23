"""Host vs public projections; responses never leak before reveal."""

from __future__ import annotations

import json
from typing import Any

from mad_xix.clock import ManualScheduler
from mad_xix.engine import GameEngine
from tests.helpers import SINGLE_DD, open_clue


def public_json(e: GameEngine, team: Any = None) -> str:
    return json.dumps(e.projection("public", team))


def assert_no_secrets(e: GameEngine) -> None:
    for team in (None, "left", "center", "right"):
        text = public_json(e, team)
        assert "SECRET" not in text, text


def test_public_never_shows_response_or_note_before_reveal(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    assert_no_secrets(engine)
    engine.pick_clue(0, 0)
    assert_no_secrets(engine)
    engine.open_buzzers()
    assert_no_secrets(engine)
    engine.buzz("left", "l1")
    assert_no_secrets(engine)
    sched.advance(18)
    assert_no_secrets(engine)
    engine.judge(False)
    assert_no_secrets(engine)
    engine.buzz("center", "c1")
    engine.judge(True)
    view = engine.projection("public")
    assert view["current"]["response"] == "SECRET-RESPONSE single 0/0"
    assert "SECRET-NOTE" not in public_json(engine)
    engine.back_to_board()
    assert_no_secrets(engine)


def test_host_sees_response_and_note(engine: GameEngine) -> None:
    engine.pick_clue(2, 3)
    view = engine.projection("host")
    assert view["current"]["response"] == "SECRET-RESPONSE single 2/3"
    assert view["current"]["note"] == "SECRET-NOTE single 2/3"
    assert view["current"]["clue"] == "single clue 2/3"
    assert view["role"] == "host"


def test_public_board_hides_dd_locations(engine: GameEngine) -> None:
    pub = engine.projection("public")
    host = engine.projection("host")
    assert "daily_double" not in pub["board"]["categories"][5]["cells"][4]
    assert host["board"]["categories"][5]["cells"][4]["daily_double"] is True
    assert pub["board"]["categories"][0]["cells"][4]["value"] == 1000


def test_dd_clue_hidden_until_wager(engine: GameEngine) -> None:
    engine.pick_clue(*SINGLE_DD)
    pub = engine.projection("public")
    assert pub["current"]["daily_double"] is True
    assert pub["current"]["clue"] is None
    host = engine.projection("host")
    assert host["current"]["max_wager"] == 1000
    engine.set_wager(500)
    pub = engine.projection("public")
    assert pub["current"]["clue"] == "single clue 5/4"
    assert pub["current"]["wager"] == 500
    assert_no_secrets(engine)


def test_played_cells_unavailable(engine: GameEngine) -> None:
    open_clue(engine, 1, 2)
    cell = engine.projection("public")["board"]["categories"][1]["cells"][2]
    assert cell["available"] is False


def test_timer_projection(engine: GameEngine, sched: ManualScheduler) -> None:
    open_clue(engine)
    sched.advance(2)
    t = engine.projection("public")["timer"]
    assert t["kind"] == "buzz_window"
    assert t["remaining"] == 8.0
    assert t["deadline"] == engine.projection("public")["server_time"] + 8.0


def test_final_projection_secrecy(engine: GameEngine, sched: ManualScheduler) -> None:
    engine.adjust_score("left", 1000)
    engine.adjust_score("right", 500)
    engine.end_round()
    engine.end_round()
    pub = engine.projection("public")
    assert pub["final"]["category"] == "Final Category"
    assert pub["final"]["clue"] is None
    assert pub["board"] is None

    engine.submit_final_wager("left", 777)
    engine.submit_final_wager("right", 321)
    pub = engine.projection("public")
    assert pub["final"]["teams"]["left"] == {
        "wager_submitted": True,
        "response_submitted": False,
        "wager": None,
        "response": None,
        "shown": False,
        "correct": None,
        "wager_shown": False,
    }
    own = engine.projection("public", "left")
    assert own["final"]["teams"]["left"]["wager"] == 777
    assert own["final"]["teams"]["right"]["wager"] is None
    assert engine.projection("host")["final"]["teams"]["right"]["wager"] == 321

    engine.lock_wagers()
    engine.reveal_final_clue()
    assert engine.projection("public")["final"]["clue"] == "Final clue text"
    engine.submit_final_response("left", "What is left?")
    engine.submit_final_response("right", "What is right?")
    assert "What is left?" not in public_json(engine)
    assert "What is left?" not in public_json(engine, "right")
    assert "What is left?" in public_json(engine, "left")
    assert_no_secrets(engine)

    sched.advance(60)
    pub = engine.projection("public")
    assert pub["final"]["current_team"] == "center"  # $0 still plays; lowest score first
    engine.judge(False)  # center wagered $0 (defaulted at lock)
    engine.reveal_final_wager()
    pub = engine.projection("public")
    assert pub["final"]["current_team"] == "right"
    assert pub["final"]["teams"]["right"]["response"] is None
    engine.show_final_response()
    pub = engine.projection("public")
    assert pub["final"]["teams"]["right"]["response"] == "What is right?"
    assert pub["final"]["teams"]["right"]["wager"] is None  # wager shown after judging
    engine.judge(True)
    for team in (None, "left", "center"):  # ruled: the ruling is public, the wager isn't
        ft = engine.projection("public", team)["final"]["teams"]["right"]
        assert ft["correct"] is True and ft["wager"] is None and not ft["wager_shown"]
        assert "321" not in public_json(engine, team)
    assert engine.projection("public", "right")["final"]["teams"]["right"]["wager"] == 321
    assert engine.projection("host")["final"]["teams"]["right"]["wager"] == 321
    engine.reveal_final_wager()
    pub = engine.projection("public")
    assert pub["final"]["teams"]["right"]["wager_shown"] is True
    assert pub["final"]["teams"]["right"]["wager"] == 321
    assert pub["final"]["teams"]["right"]["correct"] is True
    assert pub["final"]["teams"]["left"]["response"] is None
    assert_no_secrets(engine)

    engine.judge(False)
    engine.reveal_final_wager()
    engine.show_standings()
    pub = engine.projection("public")
    assert pub["final"]["response"] == "SECRET-FINAL-RESPONSE"
    assert [t["score"] for t in pub["teams"]] == [223, 0, 821]
    teams: list[Any] = [None, "left", "center", "right"]
    for team in teams:  # the Final note never reaches TV or phones
        assert "SECRET-FN" not in public_json(engine, team)
        assert "note" not in engine.projection("public", team)["final"]
    assert engine.projection("host")["final"]["note"] == "SECRET-FN-NOTE"


def test_tiebreaker_not_projected_before_it_starts(engine: GameEngine) -> None:
    """Until play_tiebreaker, no view carries any of its content (tests/test_tiebreaker.py covers
    each step after that)."""
    open_clue(engine)
    for team in (None, "left", "center", "right"):
        assert "Tiebreaker" not in public_json(engine, team)
    host = json.dumps(engine.projection("host"))
    assert "Tiebreaker" not in host and "SECRET-TB" not in host


def test_projections_are_json_serializable(engine: GameEngine) -> None:
    open_clue(engine)
    json.dumps(engine.projection("host"))
    json.dumps(engine.projection("public", "center"))


def test_public_and_host_projection_carry_theme(engine: GameEngine) -> None:
    assert engine.projection("public")["theme"] == {}
    assert engine.projection("host")["theme"] == {}
    engine.game.theme["accent"] = "#c8102e"
    assert engine.projection("public", "left")["theme"] == {"accent": "#c8102e"}
    assert engine.projection("host")["theme"] == {"accent": "#c8102e"}


def test_projection_theme_is_expanded(engine: GameEngine) -> None:
    engine.game.theme["board"] = "#0b5d3b"
    for view in (engine.projection("public"), engine.projection("host")):
        assert view["theme"]["board"] == "#0b5d3b"
        assert {"board_light", "board_deep", "ink", "control"} <= set(view["theme"])
    assert engine.game.theme == {"board": "#0b5d3b"}  # stored content stays overrides-only


def test_final_note_never_public_in_any_final_or_tiebreaker_phase(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    """The host-only Final note stays out of the board and every phone at each step."""

    def check() -> None:
        for team in (None, "left", "center", "right"):
            assert "SECRET-FN" not in public_json(engine, team), engine.state.phase
            final = engine.projection("public", team)["final"]
            assert final is None or "note" not in final

    engine.adjust_score("left", 500)
    engine.adjust_score("center", 500)
    check()
    engine.end_round()
    engine.end_round()
    check()  # final_wagers
    engine.lock_wagers()
    check()
    engine.reveal_final_clue()
    engine.submit_final_response("left", "What is left?")
    check()  # final_answering
    sched.advance(60)
    check()
    for _ in range(3):
        engine.show_final_response()
        check()
        engine.judge(False)
        check()
        engine.reveal_final_wager()
        check()
    engine.show_standings()
    check()
    engine.play_tiebreaker()
    check()
    engine.show_tiebreaker_clue()
    check()
    engine.open_buzzers()
    check()
    engine.buzz("left", "left-phone", "Ann")
    check()
    engine.judge(True)
    check()
    engine.show_standings()
    check()
