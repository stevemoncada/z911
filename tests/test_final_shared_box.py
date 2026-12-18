"""Final: one shared live wager + response box per team, and the Final team lock (delta D6)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.engine import MAX_FINAL_RESPONSE_LEN, GameEngine, GameError, Phase
from mad_xix.hub import TEAM_LOCK_PHASES, TEAMS_LOCKED, TEAMS_LOCKED_STARTED, Connection, Hub
from tests.test_final import to_final
from tests.test_server import Client, Msg, client, game_server, host_page, phase, run

# ---- engine ----------------------------------------------------------------------------------


def test_wager_validated_cleared_and_defaulted(engine: GameEngine) -> None:
    to_final(engine, 1000, -300, 0)
    with pytest.raises(GameError, match=r"between \$0 and \$1,000"):
        engine.submit_final_wager("left", 1001)
    with pytest.raises(GameError):
        engine.submit_final_wager("left", -5)
    with pytest.raises(GameError, match=r"between \$0 and \$0"):
        engine.submit_final_wager("center", 1)  # negative score: only $0
    fin = engine.state.final
    assert fin is not None
    assert fin.wagers == {}  # rejected wagers aren't saved
    engine.apply({"type": "final_wager", "team": "left", "amount": 600})
    engine.apply({"type": "final_wager", "team": "left", "amount": 750})  # last write wins
    assert fin.wagers == {"left": 750}
    engine.apply({"type": "final_wager", "team": "left", "amount": None})  # box emptied
    assert fin.wagers == {}
    engine.lock_wagers()
    assert fin.wagers == {"left": 0, "center": 0, "right": 0}


def test_live_response_keeps_typing_and_last_saved_is_the_answer(
    engine: GameEngine, sched: ManualScheduler
) -> None:
    to_final(engine, 1000, 500, 0)
    engine.lock_wagers()
    engine.reveal_final_clue()
    fin = engine.state.final
    assert fin is not None
    for partial in ("W", "What is ", "What is Par", "What is Paris "):
        engine.apply({"type": "final_response", "team": "left", "response": partial})
    # Saved as typed: the trailing space survives so the phones' echo doesn't eat it.
    assert fin.responses["left"] == "What is Paris "
    assert engine.projection("public", "left")["final"]["teams"]["left"]["response"] == (
        "What is Paris "
    )
    # Everyone else sees it stripped (host) or not at all (other teams, TV).
    assert engine.projection("host")["final"]["teams"]["left"]["response"] == "What is Paris"
    assert engine.projection("public", "center")["final"]["teams"]["left"]["response"] is None
    assert engine.projection("public")["final"]["teams"]["left"]["response_submitted"] is True

    engine.submit_final_response("center", "Who is X")
    engine.submit_final_response("center", "   ")  # blank clears
    assert "center" not in fin.responses
    engine.submit_final_response("right", "x" * (MAX_FINAL_RESPONSE_LEN + 50))
    assert len(fin.responses["right"]) == MAX_FINAL_RESPONSE_LEN
    with pytest.raises(GameError):
        engine.apply({"type": "final_response", "team": "left", "response": 7})

    sched.advance(59.5)
    engine.submit_final_response("left", "  What is Texas  ")  # late edit before the buzzer
    sched.advance(0.5)
    assert engine.state.phase == Phase.FINAL_REVEAL
    # Whatever was saved at time-out is the answer, stripped; the cleared team has none.
    assert fin.responses == {"left": "What is Texas", "right": "x" * MAX_FINAL_RESPONSE_LEN}
    with pytest.raises(GameError):
        engine.submit_final_response("left", "too late")


# ---- hub: shared box across phones -----------------------------------------------------------


def _player(team: str, device: str, name: str) -> Msg:
    return {"role": "player", "team": team, "device": device, "name": name}


def _hello(team: str, device: str, name: str) -> Msg:
    return {"type": "hello", **_player(team, device, name)}


def _left(s: Msg) -> Msg:
    """Team left's Final entry ({} before Final, so predicates just don't match yet)."""
    return dict(s["final"]["teams"]["left"]) if s["final"] else {}


async def _to_final(host: Client) -> None:
    await host.send({"type": "adjust_score", "team": "left", "delta": 1000})
    await host.send({"type": "adjust_score", "team": "center", "delta": 500})
    await host.send({"type": "end_round"})
    await host.send({"type": "end_round"})
    await host.state(phase("final_wagers"))


async def _shared_box(tmp_path: Path) -> None:
    async with (
        game_server(tmp_path) as addr,
        host_page(addr) as host,
        client(addr, {"role": "board"}) as board,
        client(addr, _player("left", "L1", "Ann")) as l1,
        client(addr, _player("left", "L2", "Bo")) as l2,
        client(addr, _player("center", "C1", "Cy")) as c1,
    ):
        await _to_final(host)

        # Wager: one phone types, the teammate's phone sees it; the other team only sees "in".
        await l1.send({"type": "final_wager", "amount": 400})
        s = await l2.state(lambda s: _left(s).get("wager") == 400)
        assert _left(s)["wager_submitted"]
        await l2.send({"type": "final_wager", "amount": 1500})  # over max(0, score)
        assert await l2.error() == "wager must be between $0 and $1,000"
        await l2.send({"type": "final_wager", "amount": 900})  # last write wins
        await l1.state(lambda s: _left(s).get("wager") == 900)
        other = await c1.state(lambda s: bool(_left(s).get("wager_submitted")))
        assert _left(other)["wager"] is None
        tv = await board.state(lambda s: bool(_left(s).get("wager_submitted")))
        assert _left(tv)["wager"] is None

        await host.send({"type": "lock_wagers"})
        await host.state(phase("final_locked"))
        await host.send({"type": "reveal_final_clue"})
        await host.state(phase("final_answering"))

        # Response: live, raw for the team's own phones, never leaked to the other team / TV.
        await l2.send({"type": "final_response", "response": "What is Par"})
        await l1.state(lambda s: _left(s).get("response") == "What is Par")
        await l1.send({"type": "final_response", "response": "What is Paris "})
        s = await l2.state(lambda s: _left(s).get("response") == "What is Paris ")
        theirs = await c1.state(lambda s: bool(_left(s).get("response_submitted")))
        tv = await board.state(lambda s: bool(_left(s).get("response_submitted")))
        assert _left(theirs)["response"] is None and _left(tv)["response"] is None
        assert "Paris" not in json.dumps(theirs) + json.dumps(tv)
        assert "SECRET" not in json.dumps(theirs) + json.dumps(tv) + json.dumps(s)
        await l2.send({"type": "final_response", "response": ""})  # empty clears
        s = await l1.state(lambda s: _left(s).get("response_submitted") is False)
        assert _left(s)["response"] == ""


def test_teammates_share_one_live_box(tmp_path: Path) -> None:
    run(_shared_box, tmp_path)


# ---- hub: team lock during Final -------------------------------------------------------------


def _drain(conn: Connection) -> list[Msg]:
    out: list[Msg] = []
    while not conn.outbox.empty():
        item = conn.outbox.get_nowait()
        if item is not None and not item.startswith("\x00"):
            out.append(json.loads(item))
    return out


def _say(hub: Hub, conn: Connection, msg: Msg) -> list[Msg]:
    hub.handle_text(conn, json.dumps(msg))
    return _drain(conn)


def _joined(replies: list[Msg], team: str) -> bool:
    return any(m["type"] == "welcome" and m["team"] == team for m in replies)


def _refused(replies: list[Msg]) -> bool:
    return {"type": "error", "message": TEAMS_LOCKED} in replies


def test_team_switch_blocked_during_final(engine: GameEngine, sched: ManualScheduler) -> None:
    hub = Hub(lambda: engine)
    phone = hub.connect()
    assert _joined(_say(hub, phone, _hello("left", "L1", "Ann")), "left")
    # Before Final a phone may switch freely.
    assert _joined(_say(hub, phone, _hello("right", "L1", "Ann")), "right")
    assert _joined(_say(hub, phone, _hello("left", "L1", "Ann")), "left")

    to_final(engine, 1000, 500, 0)
    for step in (None, engine.lock_wagers, engine.reveal_final_clue):
        if step:
            step()
        assert engine.state.phase in TEAM_LOCK_PHASES
        # Same connection, another team: refused, and it stays on its team.
        assert _refused(_say(hub, phone, _hello("center", "L1", "Ann")))
        assert phone.team == "left"
        # Same team (a reconnect or a rename) is fine.
        assert _joined(_say(hub, phone, _hello("left", "L1", "Annie")), "left")

    # After `leave` (the pick screen) the device is still pinned to its last team...
    _say(hub, phone, {"type": "leave"})
    assert _refused(_say(hub, phone, _hello("right", "L1", "Ann")))
    # ...and so is a new connection from the same device id; its own team still works.
    again = hub.connect()
    assert _refused(_say(hub, again, _hello("center", "L1", "Ann")))
    assert _joined(_say(hub, again, _hello("left", "L1", "Ann")), "left")
    # A brand-new device may join any team.
    assert _joined(_say(hub, hub.connect(), _hello("right", "NEW", "Dee")), "right")

    # From final_reveal on, the Final lock gives way to the game-started lock (Z91-1037)...
    sched.advance(60)
    assert engine.state.phase == Phase.FINAL_REVEAL
    assert {"type": "error", "message": TEAMS_LOCKED_STARTED} in _say(
        hub, phone, _hello("center", "L1", "Ann")
    )
    # ...until the game is reset.
    engine.reset_game()
    assert _joined(_say(hub, phone, _hello("center", "L1", "Ann")), "center")
    assert _joined(_say(hub, again, _hello("right", "L1", "Ann")), "right")
