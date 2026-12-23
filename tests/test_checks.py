"""validate_game warnings (mad_xix/checks.py): answer leaks, duplicate responses, long text."""

from __future__ import annotations

from mcp.client.client import Client

from mad_xix.content import Clue, Game
from mad_xix.store import ActiveGame
from tests.helpers import make_game
from tests.test_editor import call, run


def board(**kw: str) -> Game:
    """A blank game with one clue at single category 1 row 1 ($200)."""
    g = Game()
    cat = g.single.categories[0]
    cat.title = kw.get("title", "")
    cat.intro = kw.get("intro", "")
    cat.clues[0] = Clue(
        clue=kw.get("clue", ""), response=kw.get("response", ""), note=kw.get("note", "")
    )
    return g


WHERE = "single category 1 row 1 ($200)"


def leaks(g: Game) -> list[str]:
    return [w for w in g.warnings() if "appears in" in w]


def test_bridge_example_warns_and_names_the_row() -> None:
    g = board(
        clue="The world's longest suspension bridge spans the Narrows",
        response="The Verrazzano-Narrows Bridge",
    )
    assert f'{WHERE}: response word "bridge" appears in the clue' in g.warnings()
    assert f'{WHERE}: response word "narrows" appears in the clue' in g.warnings()
    assert not any("bridge" in p for p in g.validate())  # a warning, never a problem


def test_clean_clue_has_no_warning() -> None:
    g = board(clue="This 1883 span links two boroughs", response="What is the Brooklyn Bridge?")
    noise = ("tiebreaker: missing", "Daily Double")  # board() flags no DDs and no tiebreaker
    assert [w for w in g.warnings() if not any(n in w for n in noise)] == []


def test_case_accents_and_punctuation_are_ignored() -> None:
    g = board(clue="Beyoncé's hit; the QUEEN of pop", response="Beyonce")
    assert leaks(g) == [f'{WHERE}: response word "beyonce" appears in the clue']
    g = board(clue="A café in Paris", response="CAFE!!")
    assert leaks(g) == [f'{WHERE}: response word "cafe" appears in the clue']


def test_plurals_stem() -> None:
    assert leaks(board(clue="These sweet berries grow wild", response="Berry"))
    assert leaks(board(clue="A box of cookies", response="Cookie"))
    assert leaks(board(clue="Many foxes live here", response="Fox"))
    assert leaks(board(clue="The bus stops", response="Buses"))
    assert leaks(board(clue="Several glass objects", response="Glasses"))


def test_words_inside_other_words() -> None:
    g = board(clue="This polar region is cold", response="Polar bear")
    assert leaks(g) == [f'{WHERE}: response word "polar" appears in the clue']
    g = board(clue="The polarbear exhibit", response="Polar")
    assert leaks(g) == [f'{WHERE}: response word "polar" appears in the clue']
    g = board(clue="A polar region", response="Polarbear")
    assert leaks(g) == [f'{WHERE}: response word "polarbear" appears in the clue']


def test_short_embedded_word_is_not_a_leak() -> None:
    # "king" only ends "making" with two letters left over: not a compound, no warning.
    assert leaks(board(clue="Famous for making pies", response="King")) == []
    g = board(clue="Raised over a moat", response="Drawbridge")
    assert leaks(g) == []
    g = board(clue="A drawbridge over a moat", response="Bridge")
    assert leaks(g) == [f'{WHERE}: response word "bridge" appears in the clue']
    # three-letter words only match whole words
    assert leaks(board(clue="A catalog of items", response="Cat")) == []


def test_stopwords_and_small_words_are_ignored() -> None:
    g = board(clue="The cat sat on the mat of this house", response="What is the House of Lords?")
    assert leaks(g) == [f'{WHERE}: response word "house" appears in the clue']
    g = board(clue="The name of the game is on it", response="What is the one of us?")
    assert leaks(g) == []


def test_category_title_and_intro_are_checked() -> None:
    g = board(
        clue="Hot drink", response="Coffee", title="Coffee Time", intro="Every response is a drink"
    )
    assert leaks(g) == [f'{WHERE}: response word "coffee" appears in the category title']
    g = board(clue="Hot drink", response="Drink", intro="Every response is a drink")
    assert leaks(g) == [f'{WHERE}: response word "drink" appears in the clue'] + [
        f'{WHERE}: response word "drink" appears in the intro'
    ]


def test_accept_alternates_count_and_not_is_ignored() -> None:
    g = board(
        clue="A famous Dalmatian film", response="101 Pups", note="Accept: Dalmatians; Not: Pups"
    )
    assert f'{WHERE}: response word "dalmatians" appears in the clue' in leaks(g)
    g = board(clue="This animal sheds fur", response="Wolf", note="accept: Fur Ball. Not: Animal")
    assert leaks(g) == [f'{WHERE}: response word "fur" appears in the clue']
    g = board(clue="This animal howls", response="Wolf", note="Accept: wolves. Not: animal, howls")
    assert leaks(g) == []
    g = board(clue="This animal howls", response="Wolf", note="Pronounced WUUF, animal")
    assert leaks(g) == []  # only text after "Accept:" counts


def test_accept_stops_at_the_next_label() -> None:
    g = board(clue="Seen in the Daily", response="Wolf", note="Accept: wolves. Src: The Daily")
    assert leaks(g) == []
    g = board(clue="A fur coat", response="Wolf", note="Src: The Daily. Accept: fur ball")
    assert leaks(g) == [f'{WHERE}: response word "fur" appears in the clue']


def test_text_after_not_is_ignored_even_before_a_later_accept() -> None:
    g = board(clue="A fur coat", response="Wolf", note="Not: fur. Accept: fur ball")
    assert leaks(g) == []
    g = board(clue="A fur coat", response="Wolf", note="Accept: wolves; Not: fur. Accept: fur")
    assert leaks(g) == []


def test_final_and_tiebreaker_are_covered() -> None:
    g = Game()
    g.final.category = "Rivers"
    g.final.clue = "This river is the longest in Africa"
    g.final.response = "The Nile River"
    g.final.note = "Accept: Nile"
    g.tiebreaker.category = "Planets"
    g.tiebreaker.clue = "The red planet"
    g.tiebreaker.response = "Mars"
    g.tiebreaker.note = "Accept: Red Planet"
    got = leaks(g)
    assert 'final: response word "river" appears in the clue' in got
    assert 'final: response word "river" appears in the category title' in got
    assert 'tiebreaker: response word "planet" appears in the clue' in got
    assert 'tiebreaker: response word "planet" appears in the category title' in got
    assert not any('"mars"' in w for w in got)


def test_duplicate_responses_across_the_board() -> None:
    g = Game()
    g.single.categories[0].clues[0] = Clue(clue="a", response="What is Paris?")
    g.double.categories[2].clues[3] = Clue(clue="b", response="the PARIS")
    g.final.response = "Paris"
    g.tiebreaker.response = "Rome"
    g.single.categories[1].clues[1] = Clue(clue="c", response="Rome")
    dups = [w for w in g.warnings() if w.startswith("duplicate")]
    assert dups == [
        'duplicate response "What is Paris?" at single category 1 row 1 ($200), '
        "double category 3 row 4 ($1,600), final",
        'duplicate response "Rome" at single category 2 row 2 ($400), tiebreaker',
    ]
    assert not [w for w in Game().warnings() if w.startswith("duplicate")]  # blanks ignored


def test_long_text() -> None:
    g = Game()
    g.single.categories[0].title = "A" * 21
    g.single.categories[1].title = "Extraordinarily"
    g.single.categories[2].title = "Twenty chars exactly"  # 20: fine
    g.single.categories[0].clues[0] = Clue(clue="x" * 251, response="y" * 41)
    g.single.categories[0].clues[1] = Clue(clue="x" * 250, response="y" * 40)
    g.final.clue = "z" * 300
    g.tiebreaker.response = "w" * 50
    g.team_names["left"] = "Sixteen letters!!"
    got = g.warnings()
    assert "single category 1: title is 21 characters (limit 20): " + "A" * 21 in got
    assert any(
        w.startswith('single category 2: title word "Extraordinarily" is 15 letters') for w in got
    )
    assert not any("category 3" in w for w in got)
    g.single.categories[3].title = "Verrazzano-Narrows"  # words split on hyphens: 10 and 7
    assert not any("category 4" in w for w in g.warnings())
    assert "single category 1 row 1 ($200): clue is 251 characters (limit 250)" in got
    assert "single category 1 row 1 ($200): response is 41 characters (limit 40)" in got
    assert not any("row 2" in w and "single category 1" in w for w in got)
    assert "final: clue is 300 characters (limit 250)" in got
    assert "tiebreaker: response is 50 characters (limit 40)" in got
    assert "team left: name is 17 characters (limit 15)" in got


def test_old_game_json_without_final_note_still_checks() -> None:
    g = Game.from_dict(
        {"final": {"category": "Rivers", "clue": "Longest river", "response": "Nile"}}
    )
    assert g.final.note == ""
    assert leaks(g) == []


def test_validate_game_surfaces_leaks_but_stays_ready() -> None:
    async def body(c: Client, active: ActiveGame) -> None:
        gid = (await call(c, "create_game", name="Leaky"))["game_id"]
        full = make_game()
        full.single.categories[0].clues[0] = Clue(
            clue="The world's longest suspension bridge", response="The Verrazzano-Narrows Bridge"
        )
        active.store.update_game(gid, lambda g: g.__dict__.update(full.__dict__))
        out = await call(c, "validate_game", game=gid)
        assert out["ready"] is True and out["problems"] == []
        assert f'{WHERE}: response word "bridge" appears in the clue' in out["warnings"]

    run(body)
