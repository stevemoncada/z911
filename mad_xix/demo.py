"""Dev convenience: write a fully-populated demo game into the local DB and make it active.

    make seed-demo                      # or: MAD_XIX_DB=path uv run python -m mad_xix.demo

Writes (or overwrites) the game named ``Rehearsal``: 6 categories x 5 clues for Single and Double,
plus Final and a tiebreaker, with realistic-length text (including one deliberately long clue)
so the Board's layout and auto-fit can be checked with real content. A few categories carry an
intro line (the category's ``intro``). Its live state is cleared, so it starts from a fresh Single
Jeopardy board. A running server keeps its in-memory game: restart it to pick the demo up.
"""

from __future__ import annotations

import os
import sys

from .content import Category, Clue, FinalClue, Game, Round, TiebreakerClue
from .store import GameStore

DEMO_GAME_NAME = "Rehearsal"  # was "Demo" until Z91-1035

# (category title, [(clue, response), x5 from $200/$400 down to $1,000/$2,000])
_Cat = tuple[str, list[tuple[str, str]]]

_SINGLE: list[_Cat] = [
    (
        "World Capitals",
        [
            ("This city on the Seine is home to the Louvre", "What is Paris?"),
            ("Canberra, not Sydney, is the capital of this country", "What is Australia?"),
            (
                "Situated at 3,640 m, it's the world's highest administrative capital",
                "What is La Paz?",
            ),
            ("The name of this Kazakh capital means 'the capital' in Kazakh", "What is Astana?"),
            (
                "Its name means 'bay of smokes', for the steam from its hot springs",
                "What is Reykjavik?",
            ),
        ],
    ),
    (
        "Breakfast Of Champions",
        [
            (
                "Eggs, ham, hollandaise and an English muffin make this brunch classic",
                "What are eggs Benedict?",
            ),
            ("Shakshuka poaches eggs in a sauce made mostly of this fruit", "What is the tomato?"),
            (
                "This Japanese breakfast staple is fermented soybeans with a famously sticky feel",
                "What is natto?",
            ),
            (
                "A full English breakfast traditionally includes this sausage made with blood",
                "What is black pudding?",
            ),
            (
                "Kellogg's Corn Flakes were first sold in 1906 in this Michigan city",
                "What is Battle Creek?",
            ),
        ],
    ),
    (
        "Science!",
        [
            ("H2O is the chemical formula for this", "What is water?"),
            ("This planet has the most confirmed moons in our solar system", "What is Saturn?"),
            ("The mitochondria is often called this part of the cell", "What is the powerhouse?"),
            ("Element 79, its symbol comes from the Latin aurum", "What is gold?"),
            (
                "This constant, about 6.022 x 10^23, counts particles per mole",
                "What is Avogadro's number?",
            ),
        ],
    ),
    (
        "Potent Potables",
        [
            ("A Moscow mule is served in a mug made of this metal", "What is copper?"),
            ("Tequila must be made from this plant", "What is blue agave?"),
            (
                "This Italian aperitif gives a Negroni its red color and bitter bite",
                "What is Campari?",
            ),
            ("Sake is brewed from this grain", "What is rice?"),
            ("Single-malt Scotch comes from one of these, not one cask", "What is a distillery?"),
        ],
    ),
    (
        "The 90s",
        [
            (
                "This boy band asked us to 'Quit playing games with my heart'",
                "Who are the Backstreet Boys?",
            ),
            ("The Tamagotchi, a 1996 craze, was a virtual one of these", "What is a pet?"),
            (
                "In 1991 this city's wall had just come down and Germany was newly reunified",
                "What is Berlin?",
            ),
            ("This 1997 film was the first to gross over $1 billion worldwide", "What is Titanic?"),
            (
                "Launched in 1990, this telescope needed a 1993 fix for its flawed mirror",
                "What is Hubble?",
            ),
        ],
    ),
    (
        "Before & After",
        [
            (
                "Famous mouse meets a magic land: Mickey ___ Kingdom",
                "What is Mickey Mouse Kingdom?",
            ),
            (
                "Peanut butter sandwich meets a jelly-filled pastry",
                "What is peanut butter jelly doughnut?",
            ),
            (
                "Fast-food clown who's also a Scottish Highlands clan",
                "What is Ronald McDonald Clan?",
            ),
            ("Apple's tablet meets the Greek epic about Troy", "What is the iPad Iliad?"),
            ("Shakespeare's Danish prince meets a city in Ohio", "What is Hamlet Toledo?"),
        ],
    ),
]

_LONG_CLUE = (
    "On a cold January afternoon in 1969, this British band climbed onto the roof of their "
    "Apple Corps headquarters at 3 Savile Row in London and played an unannounced 42-minute set "
    "for startled office workers below, until the Metropolitan Police arrived and asked them to "
    "turn it down; it turned out to be their final public performance together"
)

_DOUBLE: list[_Cat] = [
    (
        "Rock & Roll Rooftops",
        [
            ("'Purple Rain' was the signature song of this Minneapolis legend", "Who is Prince?"),
            ("Freddie Mercury fronted this band", "What is Queen?"),
            (_LONG_CLUE, "Who are the Beatles?"),
            (
                "This band's 1977 album 'Rumours' was recorded amid two breakups",
                "What is Fleetwood Mac?",
            ),
            ("Bob Dylan went electric at this 1965 festival", "What is the Newport Folk Festival?"),
        ],
    ),
    (
        "Words From Other Languages",
        [
            (
                "From German, it's a feeling of pleasure at someone else's misfortune",
                "What is schadenfreude?",
            ),
            ("This Danish word for coziness became a lifestyle trend", "What is hygge?"),
            ("Japanese for 'empty hand', it's a martial art", "What is karate?"),
            ("A Yiddish word for nerve or audacity", "What is chutzpah?"),
            ("This French phrase means 'already seen'", "What is déjà vu?"),
        ],
    ),
    (
        "U.S. National Parks",
        [
            ("Old Faithful erupts here", "What is Yellowstone?"),
            ("Half Dome and El Capitan rise above this California valley", "What is Yosemite?"),
            (
                "The deepest lake in the U.S. fills a collapsed volcano in this Oregon park",
                "What is Crater Lake?",
            ),
            (
                "This Utah park has the world's largest concentration of natural stone arches",
                "What is Arches?",
            ),
            (
                "Mammoth Cave, the world's longest known cave system, is in this state",
                "What is Kentucky?",
            ),
        ],
    ),
    (
        "Famous Firsts",
        [
            ("She was the first woman to win a Nobel Prize", "Who is Marie Curie?"),
            ("He was the first person to walk on the Moon", "Who is Neil Armstrong?"),
            (
                "In 1953 Hillary and this Sherpa were first to summit Everest",
                "Who is Tenzing Norgay?",
            ),
            (
                "The first email was sent in 1971 over this precursor to the internet",
                "What is ARPANET?",
            ),
            ("The first modern Olympic Games were held in 1896 in this city", "What is Athens?"),
        ],
    ),
    (
        "Mad Science Fiction",
        [
            (
                "HAL 9000 refuses to open the pod bay doors in this film",
                "What is 2001: A Space Odyssey?",
            ),
            (
                "Mary Shelley's 1818 novel is subtitled 'The Modern' this Greek Titan",
                "Who is Prometheus?",
            ),
            ("The Three Laws of Robotics come from this author", "Who is Isaac Asimov?"),
            ("Arrakis is the desert planet in this novel", "What is Dune?"),
            ("Philip K. Dick asked if androids dream of this", "What are electric sheep?"),
        ],
    ),
    (
        "Numbers Game",
        [
            ("A baker's dozen", "What is 13?"),
            ("The number of keys on a standard piano", "What is 88?"),
            ("The sum of the angles of a triangle, in degrees", "What is 180?"),
            ("A googol is 1 followed by this many zeros", "What is 100?"),
            (
                "The smallest number that is the sum of two cubes in two different ways",
                "What is 1,729?",
            ),
        ],
    ),
]

_FINAL = FinalClue(
    category="Inventions",
    clue=("Patented in 1876, it was first used to say 'Mr. Watson, come here, I want to see you'"),
    response="What is the telephone?",
)

# Sudden death, played only if Final ends with a tie for first (never changes a score).
_TIEBREAKER = TiebreakerClue(
    category="Space",
    clue="It's the only planet in our solar system not named after a god or goddess",
    response="What is Earth?",
    note="Accept 'the Earth'.",
)

# Authored Daily Doubles: (category, row) per round (1 in Single, 2 in Double).
_DD: dict[str, list[tuple[int, int]]] = {"single": [(2, 3)], "double": [(1, 4), (4, 2)]}

# Category intro lines (the category's ``intro``, shown on the host phone during the category
# reveal), by category index. Left blank for the others, as a real game might.
_INTROS: dict[str, dict[int, str]] = {
    "single": {
        0: "Every response is a capital city.",
        1: "All about the most important meal of the day.",
    },
    "double": {0: "Rock royalty, and one famous rooftop."},
}


def _round(cats: list[_Cat], dds: list[tuple[int, int]], intros: dict[int, str]) -> Round:
    return Round(
        categories=[
            Category(
                title=title,
                intro=intros.get(ci, ""),
                clues=[
                    Clue(
                        clue=c,
                        response=r,
                        daily_double=(ci, ri) in dds,
                    )
                    for ri, (c, r) in enumerate(clues)
                ],
            )
            for ci, (title, clues) in enumerate(cats)
        ]
    )


def demo_game() -> Game:
    return Game(
        single=_round(_SINGLE, _DD["single"], _INTROS["single"]),
        double=_round(_DOUBLE, _DD["double"], _INTROS["double"]),
        final=_FINAL,
        tiebreaker=_TIEBREAKER,
        team_names={"left": "Couch Potatoes", "center": "Kitchen Crew", "right": "The Hallway"},
    )


def seed_demo(store: GameStore) -> int:
    """Write the demo game (create or overwrite), make it active, clear its live state."""
    game = demo_game()
    names = {g.name: g.id for g in store.list_games()}
    if DEMO_GAME_NAME in names:
        game_id = names[DEMO_GAME_NAME]
        store.save_game(game_id, game)
    else:
        game_id = store.create_game(DEMO_GAME_NAME, game)
    store.set_active_game(game_id)
    store.clear_live_state(game_id)
    return game_id


def main() -> None:
    path = os.environ.get("MAD_XIX_DB", "mad_xix.db")
    store = GameStore(path)
    try:
        game_id = seed_demo(store)
    finally:
        store.close()
    print(
        f"Seeded {DEMO_GAME_NAME!r} (id {game_id}) into {path} and made it active. "
        "Restart the game server to pick it up.",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
