"""Solitaire HTTP API (mad_xix.solo_api): auth, isolation, privacy, errors, persistence."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from mad_xix.content import Game
from mad_xix.server import Config, create_app
from mad_xix.solo import reading_seconds
from mad_xix.store import GameStore
from tests.authkit import STEVE, STRANGER, FakeClerk, auth_config, session_cookie
from tests.helpers import SINGLE_DD, make_game

API = "/mad-xix/solo/api"
OTHER = "user_other_host"  # a second allowlisted user
AUTH = replace(auth_config(), host_users=frozenset({STEVE, OTHER}))
SECRETS = ("SECRET-RESPONSE", "SECRET-NOTE", "SECRET-FINAL", "SECRET-FN", "SECRET-TB")


class FakeClock:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "game.db"
    store = GameStore(path)
    store.set_active_game(store.create_game("Test", make_game()))
    store.create_game("Draft", Game())  # not ready: blank clues
    store.close()
    return path


@pytest.fixture
def app_client(db: Path, clock: FakeClock) -> Iterator[TestClient]:
    app = create_app(
        Config(auth=AUTH, db_path=str(db)), http_factory=FakeClerk().client, solo_clock=clock
    )
    with TestClient(app) as c:
        yield c


def as_user(c: TestClient, user: str | None) -> TestClient:
    c.cookies.clear()
    if user is not None:
        c.cookies.set("madxix_host", session_cookie(user, AUTH))
    return c


@pytest.fixture
def steve(app_client: TestClient) -> TestClient:
    return as_user(app_client, STEVE)


def store_of(c: TestClient) -> GameStore:
    store: GameStore = c.app.state.store  # type: ignore[attr-defined]
    return store


def game_id(c: TestClient, name: str = "Test") -> int:
    return store_of(c).game_id_by_name(name)


def new_run(c: TestClient, **extra: Any) -> dict[str, Any]:
    r = c.post(f"{API}/runs", json={"game_id": game_id(c), **extra})
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


def act(c: TestClient, run_id: int, status: int = 200, **action: Any) -> dict[str, Any]:
    r = c.post(f"{API}/runs/{run_id}/action", json=action)
    assert r.status_code == status, r.text
    body: dict[str, Any] = r.json()
    return body


def leaks(body: object) -> set[str]:
    text = json.dumps(body)
    return {s for s in SECRETS if s in text}


def clue_reading(c: TestClient, cat: int, row: int) -> float:
    clue = store_of(c).get_game(game_id(c)).round("single").clue(cat, row).clue
    return reading_seconds(clue, 15)


# ---- auth ------------------------------------------------------------------------------------

ENDPOINTS = [
    ("GET", f"{API}/games"),
    ("POST", f"{API}/runs"),
    ("GET", f"{API}/runs/1"),
    ("POST", f"{API}/runs/1/action"),
    ("POST", f"{API}/runs/1/abandon"),
    ("GET", f"{API}/settings"),
    ("PUT", f"{API}/settings"),
    ("GET", f"{API}/rating-dimensions"),
    ("GET", f"{API}/runs/1/ratings"),
    ("PUT", f"{API}/runs/1/ratings"),
]


@pytest.mark.parametrize(("method", "path"), ENDPOINTS)
def test_signed_out_is_401_and_not_allowlisted_is_403(
    app_client: TestClient, method: str, path: str
) -> None:
    c = as_user(app_client, None)
    r = c.request(method, path, json={})
    assert r.status_code == 401 and r.json() == {"error": "sign in first"}
    c.cookies.set("madxix_host", session_cookie(STEVE, AUTH)[:-2] + "xx")  # forged
    assert c.request(method, path, json={}).status_code == 401
    as_user(c, STRANGER)
    r = c.request(method, path, json={})
    assert r.status_code == 403 and r.json() == {"error": "not authorized"}
    assert r.headers["cache-control"] == "no-store"


def test_writes_refuse_cross_site_requests(steve: TestClient) -> None:
    gid = game_id(steve)
    for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        r = steve.post(f"{API}/runs", json={"game_id": gid}, headers=headers)
        assert r.status_code == 403 and r.json() == {"error": "cross-site request"}
        r = steve.put(f"{API}/settings", json={"answer": 20}, headers=headers)
        assert r.status_code == 403
    assert store_of(steve).list_solo_runs(STEVE) == []
    assert store_of(steve).load_solo_settings(STEVE)["answer"] == 10
    # Same-origin page requests are fine.
    same = {"Origin": "http://testserver", "Sec-Fetch-Site": "same-origin"}
    r = steve.post(f"{API}/runs", json={"game_id": gid}, headers=same)
    assert r.status_code == 201


def test_another_users_run_is_not_found(app_client: TestClient) -> None:
    steve = as_user(app_client, STEVE)
    run_id = new_run(steve)["run"]["id"]
    other = as_user(app_client, OTHER)
    assert other.get(f"{API}/runs/{run_id}").status_code == 404
    assert other.get(f"{API}/runs/999").json() == {"error": "no such run"}  # same as missing
    r = other.post(f"{API}/runs/{run_id}/action", json={"type": "reveal_all_categories"})
    assert r.status_code == 404
    assert other.post(f"{API}/runs/{run_id}/abandon").status_code == 404
    games = {g["name"]: g for g in other.get(f"{API}/games").json()["games"]}
    assert games["Test"]["active_run"] is None
    # The other user can start their own run of the same game; Steve's is untouched.
    other_run = new_run(other)["run"]["id"]
    assert other_run != run_id
    steve = as_user(app_client, STEVE)
    body = steve.get(f"{API}/runs/{run_id}").json()
    assert body["run"]["status"] == "active" and body["view"]["phase"] == "reveal"
    assert steve.get(f"{API}/runs/{other_run}").status_code == 404


# ---- games + runs ----------------------------------------------------------------------------


def test_games_list_and_creating_runs(steve: TestClient) -> None:
    games = {g["name"]: g for g in steve.get(f"{API}/games").json()["games"]}
    assert games["Test"]["ready"] is True and games["Test"]["problems"] == []
    draft = games["Draft"]["problems"]
    assert games["Draft"]["ready"] is False and draft == Game().validate()
    assert "single category 1: missing title" in draft
    assert games["Test"]["active_run"] is None and games["Test"]["finished"] == []

    # Not ready / unknown / malformed.
    r = steve.post(f"{API}/runs", json={"game_id": game_id(steve, "Draft")})
    assert r.status_code == 400 and "ready" in r.json()["error"]
    assert steve.post(f"{API}/runs", json={"game_id": 999}).status_code == 404
    for body in ({}, {"game_id": "1"}, {"game_id": True}, {"game_id": 1, "replace": "yes"}):
        assert steve.post(f"{API}/runs", json=body).status_code == 400
    assert steve.post(f"{API}/runs", content=b"nope").status_code == 400
    assert steve.post(f"{API}/runs", json=[1]).status_code == 400
    big = json.dumps({"game_id": 1, "pad": "x" * 9000})
    assert steve.post(f"{API}/runs", content=big).status_code == 413

    first = new_run(steve)
    assert first["run"]["game_name"] == "Test" and first["run"]["status"] == "active"
    assert first["view"]["phase"] == "reveal" and first["view"]["score"] == 0
    assert not leaks(first)

    # A second run of the same game: 409 naming the active one, unless replace.
    r = steve.post(f"{API}/runs", json={"game_id": game_id(steve)})
    assert r.status_code == 409 and r.json()["active_run"] == first["run"]["id"]
    second = new_run(steve, replace=True)
    old = steve.get(f"{API}/runs/{first['run']['id']}").json()
    assert old["run"]["status"] == "abandoned"
    r = steve.post(f"{API}/runs/{first['run']['id']}/action", json={"type": "reveal_category"})
    assert r.status_code == 409 and r.json()["error"] == "that run was abandoned"
    games = {g["name"]: g for g in steve.get(f"{API}/games").json()["games"]}
    assert games["Test"]["active_run"]["id"] == second["run"]["id"]


def test_bodies_are_capped_before_buffering(steve: TestClient) -> None:
    def chunks(n: int) -> Iterator[bytes]:
        for _ in range(n):
            yield b" " * 1024

    # A declared Content-Length over the cap is refused without reading the body.
    r = steve.post(f"{API}/runs", content=chunks(1), headers={"Content-Length": str(100_000)})
    assert r.status_code == 413 and r.json() == {"error": "request too large"}
    # Chunked (no Content-Length): refused once the running total passes the cap.
    r = steve.post(f"{API}/runs", content=chunks(64))
    assert r.status_code == 413
    assert "content-length" not in r.request.headers
    # Under the cap, chunked is fine.
    body = json.dumps({"game_id": game_id(steve)}).encode()
    r = steve.post(f"{API}/runs", content=iter([body[:5], body[5:]]))
    assert r.status_code == 201


def test_party_game_is_untouched_by_solo_play(steve: TestClient) -> None:
    active = steve.app.state.active  # type: ignore[attr-defined]
    before = active.engine.snapshot()
    saved = store_of(steve).load_live_state(active.game_id)
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=0, row=0)
    assert active.engine.snapshot() == before
    assert store_of(steve).load_live_state(active.game_id) == saved


def test_regular_clue_over_http_with_privacy(steve: TestClient, clock: FakeClock) -> None:
    run_id = new_run(steve)["run"]["id"]
    v = act(steve, run_id, type="reveal_category")["view"]
    assert v["board"]["categories"][0]["title"] == "single cat 0"
    assert v["board"]["categories"][1]["title"] is None
    v = act(steve, run_id, type="reveal_all_categories")["view"]
    assert v["phase"] == "board"

    body = act(steve, run_id, type="pick", round="single", category=0, row=0)
    assert body["view"]["phase"] == "reading" and body["view"]["current"]["clue"]
    assert not leaks(body)
    # An early buzz locks out; buzzers still open on schedule.
    body = act(steve, run_id, type="buzz")
    assert body["buzz"] == "early" and body["view"]["buzz_locked_until"] == clock.t + 1.0
    assert not leaks(body)

    # The page re-GETs when its local timer hits zero: the server settles and saves.
    clock.advance(clue_reading(steve, 0, 0))
    body = steve.get(f"{API}/runs/{run_id}").json()
    assert body["view"]["phase"] == "open" and body["view"]["timer"]["kind"] == "buzz_window"
    assert body["view"]["server_time"] == clock.t
    assert not leaks(body)
    saved = store_of(steve).get_solo_run(run_id, STEVE).state
    assert saved["phase"] == "open"

    body = act(steve, run_id, type="buzz")
    assert body["buzz"] == "won" and body["view"]["phase"] == "answering"
    assert not leaks(body)
    body = act(steve, run_id, type="reveal")
    assert body["view"]["current"]["response"] == "SECRET-RESPONSE single 0/0"
    assert body["view"]["current"]["note"] == "SECRET-NOTE single 0/0"
    body = act(steve, run_id, type="grade", correct=True)
    assert body["view"]["score"] == 200 and body["view"]["can_undo"] is True
    body = act(steve, run_id, type="back_to_board")
    assert body["view"]["phase"] == "board" and not leaks(body)
    assert store_of(steve).get_solo_run(run_id, STEVE).score == 200

    # Undo walks back the grade (cell stays played).
    body = act(steve, run_id, type="undo")
    assert body["view"]["score"] == 0
    assert body["view"]["board"]["categories"][0]["cells"][0]["played"] is True


def test_errors_change_nothing_and_return_the_view(steve: TestClient) -> None:
    run_id = new_run(steve)["run"]["id"]
    before = store_of(steve).get_solo_run(run_id, STEVE).state
    body = act(steve, run_id, 400, type="pick", round="single", category=0, row=0)
    assert "reveal" in body["error"] and body["view"]["phase"] == "reveal"
    for bad in (
        {"type": "nope"},
        {},
        {"type": "grade", "correct": "yes"},
        {"type": "pick", "round": "single"},
        {"type": "set_wager", "amount": 5},
    ):
        body = act(steve, run_id, 400, **bad)
        assert body["error"] and body["run"]["id"] == run_id
    r = steve.post(f"{API}/runs/{run_id}/action", content=b"{bad json")
    assert r.status_code == 400
    assert store_of(steve).get_solo_run(run_id, STEVE).state == before
    assert steve.get(f"{API}/runs/abc").status_code == 404


def test_a_failed_action_still_saves_the_settle(steve: TestClient, clock: FakeClock) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=1, row=0)
    clock.advance(clue_reading(steve, 1, 0) + 10)  # reading + the whole buzz window
    # A late action: refused, but the clue has already run out and that is saved.
    body = act(steve, run_id, 400, type="reveal_category")
    assert body["view"]["phase"] == "revealed"
    assert body["view"]["current"]["outcome"] == "unanswered"
    saved = store_of(steve).get_solo_run(run_id, STEVE).state
    assert saved["phase"] == "revealed"
    # A late buzz is "too late", never a win.
    assert act(steve, run_id, type="buzz")["buzz"] == "too_late"


def test_skip_to_answer_over_http(steve: TestClient) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=0, row=0)
    body = act(steve, run_id, type="skip")
    v = body["view"]
    assert v["phase"] == "revealed" and v["current"]["outcome"] == "unanswered"
    assert v["current"]["response"] == "SECRET-RESPONSE single 0/0" and v["score"] == 0
    assert store_of(steve).get_solo_run(run_id, STEVE).state["phase"] == "revealed"
    assert "skip" in act(steve, run_id, 400, type="skip")["error"]
    assert act(steve, run_id, type="back_to_board")["view"]["phase"] == "board"


def test_daily_double_and_final_to_finished_and_back(steve: TestClient) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    cat, row = SINGLE_DD
    body = act(steve, run_id, type="pick", round="single", category=cat, row=row)
    assert body["view"]["phase"] == "dd_wager" and body["view"]["current"]["clue"] is None
    assert body["view"]["wager"] == {"min": 5, "max": 1000}
    assert not leaks(body)
    act(steve, run_id, 400, type="set_wager", amount=4)
    body = act(steve, run_id, type="set_wager", amount=1000)
    assert body["view"]["phase"] == "dd_answering" and not leaks(body)
    act(steve, run_id, type="reveal")
    assert act(steve, run_id, type="grade", correct=True)["view"]["score"] == 1000
    act(steve, run_id, type="back_to_board")

    act(steve, run_id, type="end_round")  # -> Double
    body = act(steve, run_id, type="end_round")  # -> Final
    assert body["view"]["phase"] == "final_wager" and body["view"]["final"]["clue"] is None
    assert not leaks(body)
    body = act(steve, run_id, type="set_wager", amount=500)
    assert body["view"]["phase"] == "final_answering" and not leaks(body)
    body = act(steve, run_id, type="reveal")
    assert body["view"]["final"]["response"] == "SECRET-FINAL-RESPONSE"
    body = act(steve, run_id, type="grade", correct=False)
    assert body["run"]["status"] == "finished" and body["run"]["finished_at"]
    assert body["view"]["results"]["score"] == 500
    games = {g["name"]: g for g in steve.get(f"{API}/games").json()["games"]}
    assert games["Test"]["active_run"] is None
    assert games["Test"]["finished"] == [
        {"id": run_id, "score": 500, "finished_at": body["run"]["finished_at"]}
    ]
    assert steve.post(f"{API}/runs/{run_id}/abandon").status_code == 409

    # Undo from results reopens the run.
    body = act(steve, run_id, type="undo")
    assert body["run"]["status"] == "active" and body["view"]["phase"] == "final_revealed"
    # ... unless a newer run of that game is active: then the undo is refused (409), not saved.
    act(steve, run_id, type="grade", correct=True)
    newer = new_run(steve)["run"]["id"]
    r = steve.post(f"{API}/runs/{run_id}/action", json={"type": "undo"})
    assert r.status_code == 409
    assert store_of(steve).get_solo_run(run_id, STEVE).status == "finished"
    assert store_of(steve).get_solo_run(newer, STEVE).status == "active"


def test_abandon(steve: TestClient) -> None:
    run_id = new_run(steve)["run"]["id"]
    r = steve.post(f"{API}/runs/{run_id}/abandon")
    assert r.status_code == 200 and r.json()["run"]["status"] == "abandoned"
    assert steve.post(f"{API}/runs/{run_id}/abandon").status_code == 200  # idempotent
    assert steve.get(f"{API}/runs/{run_id}").json()["run"]["status"] == "abandoned"
    assert steve.post(f"{API}/runs", json={"game_id": game_id(steve)}).status_code == 201


# ---- settings --------------------------------------------------------------------------------


def test_settings_get_put(steve: TestClient, clock: FakeClock) -> None:
    body = steve.get(f"{API}/settings").json()
    assert body["settings"] == {
        "reading_speed": 15,
        "buzz_window": 10,
        "answer": 10,
        "early_lockout": 1.0,
        "final": 60,
    }
    lim = {"default": 1.0, "min": 0.25, "max": 3.0, "step": 0.25}
    assert body["limits"]["early_lockout"] == lim

    body = steve.put(f"{API}/settings", json={"buzz_window": 5}).json()
    assert body["settings"]["buzz_window"] == 5
    body = steve.put(f"{API}/settings", json={"early_lockout": 0.5}).json()
    assert body["settings"]["buzz_window"] == 5 and body["settings"]["early_lockout"] == 0.5
    for bad in ({"buzz_window": 2}, {"early_lockout": 0.3}, {"nope": 1}, {"answer": "10"}):
        r = steve.put(f"{API}/settings", json=bad)
        assert r.status_code == 400 and r.json()["error"]
    assert steve.put(f"{API}/settings", json=[1]).status_code == 400
    assert steve.get(f"{API}/settings").json()["settings"]["buzz_window"] == 5
    as_user(steve, OTHER)
    assert steve.get(f"{API}/settings").json()["settings"]["buzz_window"] == 10  # per user
    as_user(steve, STEVE)

    # Settings apply to the next timer of a run.
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=0, row=1)
    clock.advance(clue_reading(steve, 0, 1))
    v = steve.get(f"{API}/runs/{run_id}").json()["view"]
    assert v["timer"]["kind"] == "buzz_window" and v["timer"]["duration"] == 5


# ---- page shell ------------------------------------------------------------------------------


def test_solo_page_shell_is_unthemed(app_client: TestClient) -> None:
    store = store_of(app_client)
    active = app_client.app.state.active  # type: ignore[attr-defined]
    active.edit_content(lambda g: setattr(g, "theme", {"board": "#112233"}))
    assert store.get_game(active.game_id).theme == {"board": "#112233"}
    r = as_user(app_client, None).get("/mad-xix/solo")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert '<style id="theme"></style>' in r.text
    assert "#112233" not in r.text


def test_solo_page_loads_its_scripts(app_client: TestClient) -> None:
    r = as_user(app_client, None).get("/mad-xix/solo")
    for script in ("client", "audio-files", "sounds", "phone-sounds", "solo"):
        assert re.search(rf'"/mad-xix/static/{script}\.js\?v=[0-9a-f]{{10}}"', r.text), script
    js = app_client.get("/mad-xix/static/solo.js")
    assert js.status_code == 200 and "/mad-xix/solo/api" in js.text


def test_solo_and_host_pages_link_each_other(app_client: TestClient) -> None:
    solo = as_user(app_client, None).get("/mad-xix/solo")
    assert 'href="/mad-xix/host"' in solo.text
    host = as_user(app_client, None).get("/mad-xix/host")
    assert host.status_code == 200 and 'href="/mad-xix/solo"' in host.text


@pytest.mark.parametrize(("user", "shown"), [(None, False), (STRANGER, False), (STEVE, True)])
def test_chooser_solo_link_only_for_hosts(
    app_client: TestClient, user: str | None, shown: bool
) -> None:
    r = as_user(app_client, user).get("/mad-xix")
    assert r.status_code == 200
    assert ('href="/mad-xix/solo"' in r.text) is shown
    assert "<!--solo-link-->" not in r.text


# ---- clue ratings (Z91-1061) -----------------------------------------------------------------


def rate(c: TestClient, run_id: int, status: int = 200, **body: Any) -> dict[str, Any]:
    body = {"scores": {}, "note": "", **body}
    r = c.put(f"{API}/runs/{run_id}/ratings", json=body)
    assert r.status_code == status, r.text
    out: dict[str, Any] = r.json()
    return out


def test_rating_dimensions(steve: TestClient) -> None:
    body = steve.get(f"{API}/rating-dimensions").json()
    keys = [d["key"] for d in body["dimensions"]]
    assert keys == ["difficulty", "obscurity", "category_fit", "fairness", "fun"]
    assert body["dimensions"][0]["relative_to_value"] is True
    store_of(steve).hide_rating_dimension("fun")
    keys = [d["key"] for d in steve.get(f"{API}/rating-dimensions").json()["dimensions"]]
    assert "fun" not in keys


def test_rating_a_revealed_clue(steve: TestClient, clock: FakeClock) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    # Never picked, or picked but not revealed yet: refused.
    assert "revealed" in rate(steve, run_id, 400, round="single", cat=0, row=0)["error"]
    act(steve, run_id, type="pick", round="single", category=0, row=0)
    rate(steve, run_id, 400, round="single", cat=0, row=0, scores={"fun": 2})
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()
    assert listed["ratings"] == [] and not leaks(listed)
    (item,) = listed["clues"]
    assert item["revealed"] is False and "clue" not in item and "response" not in item
    assert item["category_title"] == "single cat 0" and item["value"] == 200

    clock.advance(clue_reading(steve, 0, 0) + 0.75)
    act(steve, run_id, type="buzz")
    act(steve, run_id, type="reveal")
    act(steve, run_id, type="grade", correct=True)

    # Bad bodies, keys and values.
    for bad in (
        {"round": "triple", "cat": 0, "row": 0},
        {"round": "single", "cat": "0", "row": 0},
        {"round": "single", "cat": True, "row": 0},
        {"round": "single", "cat": 9, "row": 0},
        {"round": "single", "cat": 0, "row": 0, "scores": []},
        {"round": "single", "cat": 0, "row": 0, "scores": {"nope": 1}},
        {"round": "single", "cat": 0, "row": 0, "scores": {"fun": 4}},
        {"round": "single", "cat": 0, "row": 0, "scores": {"fun": 1.5}},
        {"round": "single", "cat": 0, "row": 0, "note": 5},
        {"round": "single", "cat": 0, "row": 0, "note": "x" * 501},
    ):
        assert rate(steve, run_id, 400, **bad)["error"]
    big = json.dumps({"round": "single", "cat": 0, "row": 0, "note": "x" * 9000})
    assert steve.put(f"{API}/runs/{run_id}/ratings", content=big).status_code == 413
    r = steve.put(
        f"{API}/runs/{run_id}/ratings",
        json={"round": "single", "cat": 0, "row": 0, "scores": {"fun": 2}},
        headers={"Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    assert store_of(steve).list_run_ratings(run_id, STEVE) == []

    # The page may send only scores + note; the rest is built server-side from the run.
    body = rate(
        steve,
        run_id,
        round="single",
        cat=0,
        row=0,
        scores={"fun": 2, "difficulty": 0},
        note="  nice ",
        snapshot={"clue": "forged"},
        outcome="wrong",
    )
    assert body["rating"]["scores"] == {"fun": 2} and body["rating"]["note"] == "nice"
    assert body["rating"]["outcome"] == "right"
    (saved,) = store_of(steve).list_run_ratings(run_id, STEVE)
    assert saved.game_id == game_id(steve) and saved.buzz_ms == 750
    assert saved.snapshot["game_name"] == "Test" and saved.snapshot["round"] == "single"
    assert saved.snapshot["response"] == "SECRET-RESPONSE single 0/0"
    assert saved.snapshot["note"] == "SECRET-NOTE single 0/0"
    assert saved.snapshot["value"] == 200 and saved.snapshot["daily_double"] is False

    # A later game edit doesn't change what the run (and the rating) saw.
    def edit(g: Game) -> None:
        g.round("single").clue(0, 0).response = "edited"

    store_of(steve).update_game(game_id(steve), edit)
    rate(steve, run_id, round="single", cat=0, row=0, scores={"fun": 3})
    (saved,) = store_of(steve).list_run_ratings(run_id, STEVE)
    assert saved.snapshot["response"] == "SECRET-RESPONSE single 0/0"
    assert saved.scores == {"fun": 3}

    # Hidden dimension: refused on write, kept on a re-save, left out of reads.
    rate(steve, run_id, round="single", cat=0, row=0, scores={"fun": 3, "fairness": -1})
    store_of(steve).hide_rating_dimension("fairness")
    rate(steve, run_id, 400, round="single", cat=0, row=0, scores={"fairness": 1})
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()
    assert listed["ratings"][0]["scores"] == {"fun": 3}
    (item,) = listed["clues"]
    assert item["revealed"] is True and item["rated"] is True and item["outcome"] == "right"
    assert item["response"] == "SECRET-RESPONSE single 0/0" and item["clue"]
    rate(steve, run_id, round="single", cat=0, row=0, scores={"fun": 1})
    assert store_of(steve).list_run_ratings(run_id, STEVE)[0].scores == {
        "fun": 1,
        "fairness": -1,
    }

    # Nothing left (dimension shown again, so no hidden score keeps the row): deleted.
    store_of(steve).set_rating_dimension("fairness")
    assert rate(steve, run_id, round="single", cat=0, row=0)["rating"] is None
    assert store_of(steve).list_run_ratings(run_id, STEVE) == []
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()
    assert listed["clues"][0]["rated"] is False


def test_rating_a_clue_the_buzz_window_ran_out_on(steve: TestClient, clock: FakeClock) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=1, row=0)
    clock.advance(clue_reading(steve, 1, 0) + 10)  # not settled by any GET yet
    body = rate(steve, run_id, round="single", cat=1, row=0, scores={"obscurity": -3})
    assert body["rating"]["outcome"] == "unanswered"
    assert store_of(steve).list_run_ratings(run_id, STEVE)[0].buzz_ms is None
    assert store_of(steve).get_solo_run(run_id, STEVE).state["phase"] == "revealed"


def test_rating_dd_and_final_on_a_finished_run(steve: TestClient) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    cat, row = SINGLE_DD
    act(steve, run_id, type="pick", round="single", category=cat, row=row)
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()
    assert listed["clues"][0]["daily_double"] is True and not leaks(listed)
    act(steve, run_id, type="set_wager", amount=300)
    act(steve, run_id, type="reveal")
    act(steve, run_id, type="grade", correct=False)
    act(steve, run_id, type="back_to_board")
    act(steve, run_id, type="end_round")
    act(steve, run_id, type="end_round")
    rate(steve, run_id, 400, round="final", cat=0, row=0, note="too soon")
    act(steve, run_id, type="set_wager", amount=0)
    act(steve, run_id, type="reveal")
    rate(steve, run_id, 400, round="final", cat=1, row=0, note="bad cell")
    act(steve, run_id, type="grade", correct=True)
    assert store_of(steve).get_solo_run(run_id, STEVE).status == "finished"

    rate(steve, run_id, round="single", cat=cat, row=row, scores={"difficulty": 1})
    body = rate(steve, run_id, round="final", cat=0, row=0, note="great final")
    assert body["rating"]["outcome"] == "right"
    dd, fin = store_of(steve).list_run_ratings(run_id, STEVE)
    assert dd.snapshot["daily_double"] is True and dd.snapshot["wager"] == 300
    assert dd.outcome == "wrong" and dd.buzz_ms is None
    assert fin.snapshot["response"] == "SECRET-FINAL-RESPONSE" and fin.snapshot["value"] is None
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()
    assert [(i["round"], i["rated"]) for i in listed["clues"]] == [
        ("single", True),
        ("final", True),
    ]
    assert listed["clues"][1]["response"] == "SECRET-FINAL-RESPONSE"


def test_ratings_abandoned_and_other_users(app_client: TestClient) -> None:
    steve = as_user(app_client, STEVE)
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=0, row=0)
    act(steve, run_id, type="skip")
    rate(steve, run_id, round="single", cat=0, row=0, scores={"fun": 1})

    other = as_user(app_client, OTHER)
    assert other.get(f"{API}/runs/{run_id}/ratings").json() == {"error": "no such run"}
    r = other.put(f"{API}/runs/{run_id}/ratings", json={"round": "single", "cat": 0, "row": 0})
    assert r.status_code == 404

    steve = as_user(app_client, STEVE)
    steve.post(f"{API}/runs/{run_id}/abandon")
    err = rate(steve, run_id, 409, round="single", cat=0, row=0, scores={"fun": 2})
    assert "abandoned" in err["error"]
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()  # still readable
    assert listed["ratings"][0]["scores"] == {"fun": 1}


def test_rating_put_needs_scores_and_note(steve: TestClient, clock: FakeClock) -> None:
    run_id = new_run(steve)["run"]["id"]
    act(steve, run_id, type="reveal_all_categories")
    act(steve, run_id, type="pick", round="single", category=0, row=0)
    clock.advance(clue_reading(steve, 0, 0) + 0.75)
    act(steve, run_id, type="buzz")
    act(steve, run_id, type="reveal")
    rate(steve, run_id, round="single", cat=0, row=0, scores={"fun": 2}, note="great")
    for partial in ({"scores": {"fun": 3}}, {"note": "x"}):
        r = steve.put(
            f"{API}/runs/{run_id}/ratings", json={"round": "single", "cat": 0, "row": 0, **partial}
        )
        assert r.status_code == 400, r.text
    listed = steve.get(f"{API}/runs/{run_id}/ratings").json()
    assert listed["ratings"][0]["scores"] == {"fun": 2}
    assert listed["ratings"][0]["note"] == "great"


def test_responses_carry_the_client_fingerprint(steve: TestClient) -> None:
    from mad_xix.version import CLIENT

    assert steve.get(f"{API}/games").headers["X-MadXix-Client"] == CLIENT
    assert as_user(steve, None).get(f"{API}/games").headers["X-MadXix-Client"] == CLIENT
