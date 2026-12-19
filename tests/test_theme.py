import pytest

from mad_xix.content import ContentError, Game
from mad_xix.theme import THEME_SLOTS, apply_theme, effective_palette, normalize_theme, theme_css


def test_default_game_has_empty_theme() -> None:
    assert Game().theme == {}
    assert Game().to_dict()["theme"] == {}


def test_theme_round_trips_through_json() -> None:
    g = Game()
    g.theme = {"accent": "#c8102e"}
    assert Game.from_dict(g.to_dict()).theme == {"accent": "#c8102e"}


def test_old_json_without_theme_loads_empty() -> None:
    d = Game().to_dict()
    del d["theme"]
    assert Game.from_dict(d).theme == {}


def test_normalize_lowercases_and_rejects() -> None:
    assert normalize_theme({"accent": "#AbCdEf"}) == {"accent": "#abcdef"}
    for bad in ({"accent": "#fff"}, {"nope": "#000000"}, {"accent": "red"}):
        with pytest.raises(ContentError):
            normalize_theme(bad)
    with pytest.raises(ContentError):
        normalize_theme(["accent"])


def test_apply_theme_merge_blank_and_reset() -> None:
    g = Game()
    apply_theme(g, {"accent": "#111111", "board": "#222222"})
    apply_theme(g, {"accent": "#333333", "board": ""})
    assert g.theme == {"accent": "#333333"}
    apply_theme(g, {"ink": "#444444"}, reset=True)
    assert g.theme == {"ink": "#444444"}


def test_effective_palette_and_slots() -> None:
    pal = effective_palette({"accent": "#123456"})
    assert list(pal) == list(THEME_SLOTS)
    assert pal["accent"] == "#123456" and pal["board"] == "#060ce9"
    assert all(s.paints for s in THEME_SLOTS.values())


def test_theme_css() -> None:
    assert theme_css({"accent": "#123456"}) == ":root{--theme-accent:#123456}"
    assert theme_css({}) == ""
