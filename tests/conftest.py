from __future__ import annotations

import random

import pytest

from mad_xix.clock import ManualScheduler
from mad_xix.content import Game
from mad_xix.engine import GameEngine
from tests.helpers import make_game


@pytest.fixture
def sched() -> ManualScheduler:
    return ManualScheduler()


@pytest.fixture
def game() -> Game:
    return make_game()


@pytest.fixture
def engine(game: Game, sched: ManualScheduler) -> GameEngine:
    e = GameEngine(game, sched, rng=random.Random(7))
    e.set_control("left")
    e.reveal_all_categories()  # tests start on a playable board (test_reveal covers the reveal)
    return e
