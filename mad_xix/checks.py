"""Non-blocking content checks behind ``Game.warnings()`` (MCP ``validate_game`` ``warnings``).

Three families: the response appearing in its own clue / category title / intro (answer leaks),
the same response used twice, and text long enough to overflow the board or a phone. Every
warning names where it is: ``single category 2 row 3 ($600)``, ``final``, ``tiebreaker`` or
``team left``. These never stop a game from being played.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mad_xix.content import ROUNDS, TEAMS, clue_value

if TYPE_CHECKING:
    from mad_xix.content import Game

MAX_TITLE_LEN = 20
MAX_TITLE_WORD_LEN = 10
MAX_CLUE_LEN = 250
MAX_RESPONSE_LEN = 40
MAX_TEAM_NAME_WARN_LEN = 15

# Small words that never count as a leak (articles, prepositions, conjunctions, pronouns, the
# question words and "to be"); anything under 3 letters is dropped as well.
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "and",
        "but",
        "for",
        "nor",
        "yet",
        "with",
        "without",
        "within",
        "from",
        "into",
        "onto",
        "upon",
        "over",
        "under",
        "about",
        "above",
        "across",
        "after",
        "against",
        "along",
        "among",
        "around",
        "as",
        "at",
        "before",
        "behind",
        "below",
        "beneath",
        "beside",
        "between",
        "beyond",
        "by",
        "down",
        "during",
        "except",
        "inside",
        "near",
        "off",
        "on",
        "out",
        "outside",
        "past",
        "per",
        "since",
        "than",
        "through",
        "throughout",
        "till",
        "toward",
        "towards",
        "until",
        "up",
        "via",
        "was",
        "were",
        "are",
        "is",
        "be",
        "been",
        "being",
        "am",
        "has",
        "have",
        "had",
        "having",
        "do",
        "does",
        "did",
        "done",
        "this",
        "that",
        "these",
        "those",
        "there",
        "here",
        "then",
        "them",
        "they",
        "their",
        "his",
        "her",
        "hers",
        "him",
        "she",
        "its",
        "our",
        "ours",
        "you",
        "your",
        "yours",
        "who",
        "whom",
        "whose",
        "what",
        "which",
        "where",
        "when",
        "why",
        "how",
        "can",
        "could",
        "may",
        "might",
        "must",
        "shall",
        "should",
        "will",
        "would",
        "not",
        "nor",
        "also",
        "too",
        "very",
        "just",
        "only",
        "any",
        "all",
        "each",
        "both",
        "some",
        "such",
        "one",
    ]
)

_LEADING_QUESTION = re.compile(r"^(what|who|where|when|whose|whom)\s+(is|are|was|were)\s+")
_ACCEPT = re.compile(r"accept\s*:", re.IGNORECASE)
_NOT = re.compile(r"\bnot\s*:", re.IGNORECASE)
_LABEL = re.compile(r"\b[a-z]+\s*:", re.IGNORECASE)  # the next "Src:", "Say:", ... ends Accept
_ARTICLES = frozenset({"a", "an", "the"})


def _fold(text: str) -> str:
    """Casefolded, accents removed (NFKD, combining marks dropped)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _tokens(text: str) -> list[str]:
    """Alphanumeric runs: "Verrazzano-Narrows" -> verrazzano, narrows; "world's" -> world, s."""
    return [t for t in re.split(r"[^0-9a-z]+", _fold(text)) if t]


def _words(text: str) -> list[str]:
    """Meaningful words: no stopwords, at least 3 letters."""
    return [t for t in _tokens(text) if len(t) >= 3 and t not in STOPWORDS]


def _stem(word: str) -> str:
    """Light plural stemming: ies -> y, then -es after s/x/z/ch/sh, then a trailing s (not ss)."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("es") and word[:-2].endswith(("s", "x", "z", "ch", "sh")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _alternates(note: str) -> str:
    """The text after "Accept:" in a note, up to the next label ("Not:", "Src:", any "Word:")
    or the end; blank without "Accept:". Nothing after any "Not:" counts, even a later
    "Accept:"."""
    stop = _NOT.search(note)
    head = note[: stop.start()] if stop else note
    m = _ACCEPT.search(head)
    if not m:
        return ""
    rest = head[m.end() :]
    label = _LABEL.search(rest)
    return rest[: label.start()] if label else rest


def _response_words(response: str, note: str) -> list[str]:
    seen: dict[str, None] = {}
    for w in _words(response) + _words(_alternates(note)):
        seen.setdefault(w)
    return list(seen)


def _plural(word: str, other: str) -> bool:
    """``other`` is ``word`` plus "s"/"es" (cookie/cookies, which the stem alone misses)."""
    return other in (word + "s", word + "es")


def _compound(part: str, whole: str) -> bool:
    """``part`` (4+ letters) starts or ends ``whole`` and leaves a word-like 3+ letters over
    (snow/snowman, bridge/drawbridge), so "king" doesn't match "making"."""
    if len(part) < 4 or len(whole) - len(part) < 3:
        return False
    return whole.startswith(part) or whole.endswith(part)


def _leaks(word: str, context: str) -> bool:
    stem = _stem(word)
    for cw in _words(context):
        if _stem(cw) == stem or _plural(word, cw) or _plural(cw, word):
            return True
        if _compound(word, cw) or _compound(cw, word):
            return True
    return False


def _normalize_response(response: str) -> str:
    folded = " ".join(_tokens(response))
    folded = _LEADING_QUESTION.sub("", folded + " ")
    return "".join(t for t in folded.split() if t not in _ARTICLES)


@dataclass
class _Entry:
    where: str
    clue: str
    response: str
    note: str
    places: list[tuple[str, str]]  # (what to call it in the warning, text to search)


def _entries(game: Game) -> list[_Entry]:
    out: list[_Entry] = []
    for rid in ROUNDS:
        for ci, cat in enumerate(game.round(rid).categories):
            for ri, c in enumerate(cat.clues):
                out.append(
                    _Entry(
                        f"{rid} category {ci + 1} row {ri + 1} (${clue_value(rid, ri):,})",
                        c.clue,
                        c.response,
                        c.note,
                        [("clue", c.clue), ("category title", cat.title), ("intro", cat.intro)],
                    )
                )
    f = game.final
    out.append(
        _Entry(
            "final",
            f.clue,
            f.response,
            f.note,
            [("clue", f.clue), ("category title", f.category)],
        )
    )
    t = game.tiebreaker
    out.append(
        _Entry(
            "tiebreaker",
            t.clue,
            t.response,
            t.note,
            [("clue", t.clue), ("category title", t.category)],
        )
    )
    return out


def answer_leaks(game: Game) -> list[str]:
    out: list[str] = []
    for e in _entries(game):
        words = _response_words(e.response, e.note)
        for place, text in e.places:
            if not text.strip():
                continue
            out += [
                f'{e.where}: response word "{w}" appears in the {place}'
                for w in words
                if _leaks(w, text)
            ]
    return out


def duplicate_responses(game: Game) -> list[str]:
    groups: dict[str, list[_Entry]] = defaultdict(list)
    for e in _entries(game):
        key = _normalize_response(e.response)
        if key:
            groups[key].append(e)
    return [
        f'duplicate response "{es[0].response.strip()}" at {", ".join(e.where for e in es)}'
        for es in groups.values()
        if len(es) > 1
    ]


def long_text(game: Game) -> list[str]:
    out: list[str] = []
    for rid in ROUNDS:
        for ci, cat in enumerate(game.round(rid).categories):
            title = cat.title.strip()
            where = f"{rid} category {ci + 1}"
            if len(title) > MAX_TITLE_LEN:
                out.append(
                    f"{where}: title is {len(title)} characters (limit {MAX_TITLE_LEN}): {title}"
                )
            for word in re.split(r"[^0-9A-Za-z\u00c0-\uffff]+", title):
                letters = len(word)
                if letters > MAX_TITLE_WORD_LEN:
                    out.append(
                        f'{where}: title word "{word}" is {letters} letters '
                        f"(limit {MAX_TITLE_WORD_LEN}); it may not fit the board tile"
                    )
    for e in _entries(game):
        if len(e.clue.strip()) > MAX_CLUE_LEN:
            out.append(
                f"{e.where}: clue is {len(e.clue.strip())} characters (limit {MAX_CLUE_LEN})"
            )
        if len(e.response.strip()) > MAX_RESPONSE_LEN:
            out.append(
                f"{e.where}: response is {len(e.response.strip())} characters "
                f"(limit {MAX_RESPONSE_LEN})"
            )
    for team in TEAMS:
        name = game.team_name(team)
        if len(name) > MAX_TEAM_NAME_WARN_LEN:
            out.append(
                f"team {team}: name is {len(name)} characters (limit {MAX_TEAM_NAME_WARN_LEN})"
            )
    return out


def content_warnings(game: Game) -> list[str]:
    return answer_leaks(game) + duplicate_responses(game) + long_text(game)
