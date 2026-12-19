import pytest

from mad_xix.content import ContentError, Game
from mad_xix.theme import (
    THEME_SLOTS,
    _mix,
    _rgb,
    apply_theme,
    effective_palette,
    expand_theme,
    normalize_theme,
    theme_css,
)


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


def test_empty_stays_empty() -> None:
    assert expand_theme({}) == {}


def test_board_only_fills_related_slots_away_from_defaults() -> None:
    out = expand_theme({"board": "#0b5d3b"})
    for slot in ("board_light", "board_deep", "ink", "control"):
        assert out[slot] != THEME_SLOTS[slot].default, slot
    assert out["board"] == "#0b5d3b"
    assert "buzzer" not in out and "times_up" not in out


def test_explicit_slot_wins() -> None:
    out = expand_theme({"board": "#0b5d3b", "ink": "#123456"})
    assert out["ink"] == "#123456"
    assert out["board_deep"] != THEME_SLOTS["board_deep"].default


def test_control_follows_accent() -> None:
    a = expand_theme({"board": "#0b5d3b", "accent": "#ff0000"})["control"]
    b = expand_theme({"board": "#0b5d3b"})["control"]
    assert a != b


def test_wrong_fills_buzzer_and_times_up() -> None:
    out = expand_theme({"wrong": "#00aa00"})
    assert out["buzzer"] != THEME_SLOTS["buzzer"].default
    assert out["times_up"] != THEME_SLOTS["times_up"].default
    assert "board_deep" not in out


def test_blank_values_ignored() -> None:
    assert expand_theme({"board": ""}) == {}


def _close(a: str, b: str, tol: int) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(_rgb(a), _rgb(b), strict=True))


def test_defaults_roughly_reproduce_todays_values() -> None:
    d = {k: THEME_SLOTS[k].default for k in ("board", "wrong")}
    out = expand_theme(d)
    assert _close(out["board_light"], THEME_SLOTS["board_light"].default, 8)
    assert _close(out["board_deep"], THEME_SLOTS["board_deep"].default, 100)
    assert _close(out["ink"], THEME_SLOTS["ink"].default, 12)
    assert _close(out["buzzer"], THEME_SLOTS["buzzer"].default, 80)
    assert _close(out["times_up"], THEME_SLOTS["times_up"].default, 80)


def test_mix() -> None:
    assert _mix("#000000", "#ffffff", 0.5) == "#808080"
