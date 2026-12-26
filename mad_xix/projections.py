"""Views of the live state, as JSON-ready dicts.

- ``host_view``: everything, including the current clue's ``response`` and ``note``, DD locations,
  Final wagers/responses, the correct Final response, the timer settings, every category title and
  the category-reveal cue (``reveal``).
- ``public_view``: what the Board and players' phones may see. Never contains a ``response``
  (or ``note``) before it is revealed, nor ever for a clue thrown out (``outcome: thrown_out``).
  Pass ``team`` for a player's phone to also include that team's own Final wager/response back
  to them. In the Final reveal another team's wager stays hidden until its step 3
  (``wager_shown``), even after its ruling (``correct``) is public. Category titles not yet
  revealed are ``null``. The tiebreaker (``tiebreak``, ``null`` until it is started): its
  category from ``tiebreak_category``, its clue from ``tiebreak_reading``, its ``response`` only
  once it has an outcome (won / still tied); its ``note`` never.

Both start with the same shared shape so clients can render from either.
"""

from __future__ import annotations

from typing import Any

from .content import NUM_CATEGORIES, NUM_ROWS, ROUNDS, TEAMS, TeamId, clue_value, top_value
from .engine import SETTING_LIMITS, TIEBREAK_PHASES, GameEngine, Phase, cell_key
from .theme import expand_theme

_CLUE_VISIBLE = (Phase.READING, Phase.OPEN, Phase.ANSWERING, Phase.REVEALED)
_FINAL_CLUE_VISIBLE = (
    Phase.FINAL_ANSWERING,
    Phase.FINAL_REVEAL,
    Phase.FINAL_STANDINGS,
    *TIEBREAK_PHASES,
)
_FINAL_RESPONSE_VISIBLE = (Phase.FINAL_STANDINGS, *TIEBREAK_PHASES)


def _timer(engine: GameEngine) -> dict[str, Any] | None:
    t = engine.state.timer
    if t is None:
        return None
    now = engine.scheduler.now()
    return {
        "kind": str(t.kind),
        "duration": t.duration,
        "deadline": t.deadline,
        "remaining": max(0.0, t.deadline - now),
    }


def _hold(engine: GameEngine) -> dict[str, Any] | None:
    """Courtesy hold on the open buzzers (Z91-1065); the hub re-stamps ``remaining`` per send."""
    deadline = engine.hold_deadline()
    cur = engine.state.current
    if deadline is None or cur is None or cur.held_team is None:
        return None
    return {
        "team": cur.held_team,
        "duration": cur.hold_seconds,
        "deadline": deadline,
        "remaining": max(0.0, deadline - engine.scheduler.now()),
    }


def _board(engine: GameEngine, *, host: bool) -> dict[str, Any] | None:
    s = engine.state
    if s.round == "final":
        return None
    rid = s.round
    rnd = engine.game.round(rid)
    played = set(s.played)
    dds = set(s.daily_doubles.get(rid, []))
    if host and rid not in s.daily_doubles:
        dds = {cell_key(rid, c, r) for c, r in rnd.daily_double_cells()}
    cats = []
    for ci in range(NUM_CATEGORIES):
        cells = []
        for ri in range(NUM_ROWS):
            key = cell_key(rid, ci, ri)
            cell: dict[str, Any] = {"value": clue_value(rid, ri), "available": key not in played}
            if host:
                cell["daily_double"] = key in dds
            cells.append(cell)
        shown = host or ci < s.categories_revealed
        cats.append({"title": rnd.categories[ci].title if shown else None, "cells": cells})
    return {"round": rid, "categories": cats}


def _current(engine: GameEngine, *, host: bool) -> dict[str, Any] | None:
    s = engine.state
    cur = s.current
    if cur is None:
        return None
    content = engine.game.round(cur.round).clue(cur.cat, cur.row)
    # A thrown-out clue is void: the public never gets its response (nor, if it was thrown out
    # before being read, its clue).
    thrown_out = cur.outcome == "thrown_out"
    out: dict[str, Any] = {
        "round": cur.round,
        "cat": cur.cat,
        "row": cur.row,
        "category": engine.game.round(cur.round).categories[cur.cat].title,
        "value": cur.value,
        "daily_double": cur.daily_double,
        "wager": cur.wager,
        "buzzed_team": cur.buzzed_team,
        "buzzed_player": cur.buzzed_player,
        "locked_teams": list(cur.locked_teams),
        "outcome": cur.outcome,
        "clue": content.clue if (host or (s.phase in _CLUE_VISIBLE and not thrown_out)) else None,
    }
    if host:
        out["response"] = content.response
        out["note"] = content.note
        if s.phase == Phase.DD_WAGER or (cur.daily_double and s.phase == Phase.READING):
            out["max_wager"] = engine.max_dd_wager()
            out["top_value"] = top_value(cur.round)
    elif s.phase == Phase.REVEALED and not thrown_out:
        out["response"] = content.response
    return out


def _reveal(engine: GameEngine) -> dict[str, Any] | None:
    """Host cue for the category reveal: the next title to show and the intro line (the category's
    own ``intro``, ``None`` when blank) of the one just shown. ``None`` in Final."""
    s = engine.state
    if s.round == "final":
        return None
    cats = engine.game.round(s.round).categories
    n = s.categories_revealed
    nxt = n if n < NUM_CATEGORIES else None
    last = n - 1 if n > 0 else None
    return {
        "revealed": n,
        "next": nxt,
        "next_title": None if nxt is None else cats[nxt].title,
        "last": last,
        "last_title": None if last is None else cats[last].title,
        "intro": None if last is None else (cats[last].intro or None),
    }


def _final_response(text: str, *, own: bool, phase: Phase) -> str:
    """A team's own phones get the shared box's raw text while answering (so a trailing space
    being typed survives the echo); everyone else, and every later phase, sees it stripped."""
    return text if own and phase == Phase.FINAL_ANSWERING else text.strip()


def _final(engine: GameEngine, *, host: bool, team: TeamId | None) -> dict[str, Any] | None:
    s = engine.state
    fin = s.final
    if fin is None:
        return None
    content = engine.game.final
    teams: dict[str, Any] = {}
    for t in fin.eligible:
        judged = t in fin.results  # step 3 done: wager shown, score applied
        current = fin.current_team == t and s.phase == Phase.FINAL_REVEAL
        shown = judged or (current and fin.shown)
        ruling = fin.results[t] if judged else (fin.ruling if current else None)
        see_all = host or t == team
        teams[t] = {
            "wager_submitted": t in fin.wagers,
            "response_submitted": t in fin.responses,
            "wager": fin.wagers.get(t) if (see_all or judged) else None,
            "response": _final_response(fin.responses.get(t, ""), own=t == team, phase=s.phase)
            if (see_all or shown)
            else None,
            "shown": shown,
            # The Right/Wrong ruling, public from step 2; the wager (and score) only from step 3.
            "correct": ruling,
            "wager_shown": judged,
        }
    out: dict[str, Any] = {
        "category": content.category,
        "clue": content.clue if (host or s.phase in _FINAL_CLUE_VISIBLE) else None,
        "eligible": list(fin.eligible),
        "reveal_order": list(fin.order),
        "current_team": fin.current_team if s.phase == Phase.FINAL_REVEAL else None,
        "teams": teams,
    }
    if host or s.phase in _FINAL_RESPONSE_VISIBLE:
        out["response"] = content.response
    if host:
        out["note"] = content.note  # host-only: never in the public view
    return out


def _tiebreak(engine: GameEngine, *, host: bool) -> dict[str, Any] | None:
    s = engine.state
    tb = s.tiebreak
    if tb is None:
        return None
    content = engine.game.tiebreaker
    out: dict[str, Any] = {
        "category": content.category.strip() or "Tiebreaker",
        "clue": content.clue if (host or s.phase != Phase.TIEBREAK_CATEGORY) else None,
        "tied": list(tb.tied),
        "locked_teams": list(tb.locked_teams),
        "buzzed_team": tb.buzzed_team,
        "buzzed_player": tb.buzzed_player,
        "outcome": tb.outcome,  # None | "won" | "still_tied"
        "winner": tb.winner,
    }
    if host:
        out["response"] = content.response
        out["note"] = content.note
    elif tb.outcome is not None:
        out["response"] = content.response
    return out


def _tiebreaker_status(engine: GameEngine) -> dict[str, Any]:
    """Host gating for "Play tiebreaker" (offered in final_standings when the top is tied)."""
    return {
        "tied": engine.tied_teams(),
        "has_content": engine.game.tiebreaker.playable,
        "played": engine.state.tiebreak is not None,
        "can_play": engine.can_play_tiebreaker,
    }


def _common(engine: GameEngine, *, host: bool, team: TeamId | None) -> dict[str, Any]:
    s = engine.state
    g = engine.game
    return {
        "seq": s.seq,
        "server_time": engine.scheduler.now(),
        "round": s.round,
        "phase": str(s.phase),
        "teams": [{"id": t, "name": g.team_name(t), "score": s.scores[t]} for t in TEAMS],
        "control": s.control,
        "board": _board(engine, host=host),
        "current": _current(engine, host=host),
        "timer": _timer(engine),
        "hold": _hold(engine),
        "times_up": s.times_up,
        "final": _final(engine, host=host, team=team),
        "tiebreak": _tiebreak(engine, host=host),
        "theme": expand_theme(g.theme),  # overrides + fill-ins (Z91-1043/1044)
        "teams_locked": engine.teams_locked,  # phones can't switch teams (Z91-1037)
    }


def public_view(engine: GameEngine, team: TeamId | None = None) -> dict[str, Any]:
    view = _common(engine, host=False, team=team)
    view["role"] = "public" if team is None else "player"
    if team is not None:
        view["my_team"] = team
    return view


def host_view(engine: GameEngine) -> dict[str, Any]:
    view = _common(engine, host=True, team=None)
    view["role"] = "host"
    view["can_undo"] = engine.can_undo
    view["tiebreaker"] = _tiebreaker_status(engine)
    view["reveal"] = _reveal(engine)
    view["rounds"] = list(ROUNDS)
    view["settings"] = dict(engine.state.settings)  # timer seconds (host Settings sheet)
    view["setting_limits"] = {k: lim.to_dict() for k, lim in SETTING_LIMITS.items()}
    return view
