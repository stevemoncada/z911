"""Shared test helpers."""

from __future__ import annotations

from mad_xix.content import NUM_CATEGORIES, NUM_ROWS, ROUNDS, Category, Clue, Game, Round, TeamId
from mad_xix.engine import GameEngine, Phase

# Daily Doubles authored at fixed cells so tests know where they are.
SINGLE_DD = (5, 4)
DOUBLE_DDS = ((0, 4), (3, 2))


def make_game() -> Game:
    """A full game; every response/note/category intro contains a SECRET marker to detect leaks."""
    rounds = {}
    for rid in ROUNDS:
        cats = []
        for c in range(NUM_CATEGORIES):
            clues = []
            for r in range(NUM_ROWS):
                dd = (rid == "single" and (c, r) == SINGLE_DD) or (
                    rid == "double" and (c, r) in DOUBLE_DDS
                )
                clues.append(
                    Clue(
                        clue=f"{rid} clue {c}/{r}",
                        response=f"SECRET-RESPONSE {rid} {c}/{r}",
                        note=f"SECRET-NOTE {rid} {c}/{r}",
                        daily_double=dd,
                    )
                )
            cats.append(
                Category(title=f"{rid} cat {c}", clues=clues, intro=f"SECRET-INTRO {rid} {c}")
            )
        rounds[rid] = Round(categories=cats)
    g = Game(single=rounds["single"], double=rounds["double"])
    g.final.category = "Final Category"
    g.final.clue = "Final clue text"
    g.final.response = "SECRET-FINAL-RESPONSE"
    g.final.note = "SECRET-FN-NOTE"
    g.tiebreaker.category = "Tiebreaker category"
    g.tiebreaker.clue = "Tiebreaker clue text"
    g.tiebreaker.response = "SECRET-TB-RESPONSE"
    g.tiebreaker.note = "SECRET-TB-NOTE"
    return g


def regular_cells(e: GameEngine) -> list[tuple[int, int]]:
    rid = e.state.round
    assert rid != "final"
    dds = {SINGLE_DD} if rid == "single" else set(DOUBLE_DDS)
    return [cell for cell in e.remaining_cells(rid) if cell not in dds]


def reveal_all(e: GameEngine) -> None:
    """Show any category titles still hidden in this round (so clues can be picked)."""
    if e.revealing_categories:
        e.reveal_all_categories()


def open_clue(e: GameEngine, cat: int = 0, row: int = 0) -> None:
    """Pick a regular clue (revealing any hidden categories first) and open buzzers."""
    reveal_all(e)
    e.pick_clue(cat, row)
    assert e.state.phase == Phase.READING
    e.open_buzzers()
    assert e.state.phase == Phase.OPEN


def play_correct(e: GameEngine, team: TeamId, cat: int, row: int) -> None:
    open_clue(e, cat, row)
    e.buzz(team, f"{team}-phone")
    e.judge(True)
    e.back_to_board()


def clear_round(e: GameEngine) -> None:
    """Kill every remaining clue in the current round (no score changes)."""
    rid = e.state.round
    assert rid != "final"
    while e.state.round == rid:
        reveal_all(e)
        cat, row = e.remaining_cells(rid)[0]
        e.pick_clue(cat, row)
        e.kill_clue()
        e.back_to_board()
