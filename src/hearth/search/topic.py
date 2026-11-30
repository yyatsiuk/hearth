"""Whether an engine's answer is about the query at all. Pure functions of their input.

An engine can answer with pages that share nothing with the question and still report
itself healthy. Measured 2026-11-30: under SearXNG's English default, yahoo answered
questions in Ukrainian, Russian, Greek, Japanese, Korean, Arabic, Hebrew, German and
Polish with ten unrelated pages each (the Russian and Polish ones with pages about their
first word, "как" and "jak"), and 4 of 15 English questions too, while duckduckgo web
answered all of them on topic. Asked for every language, it still answered one Ukrainian
query with Speedtest pages.

An engine is off-topic for a query when none of its results shares a word with the query
while another engine's results do. Only words that can name a topic count: four or more
letters, or a character pair of a script written without spaces, so "как", "jak" and "für"
do not make a page about something else relevant. A word matches a result's word with the
same first five letters (inflections: "термопасту", "термопаста"), and an address word
whose consonants agree with it, so an address written in Latin letters for a Cyrillic or
Greek name ("antigraviyni-plivki", "mousakas") still counts.
"""

import re
from collections.abc import Iterable, Sequence
from contextlib import suppress
from urllib.parse import unquote, urlsplit

from hearth.search.fusion import EngineList, FusedResult
from hearth.search.parsing import RawResult
from hearth.search.words import fold, tokens, unspaced

OFF_TOPIC = "off-topic for this query"
_OPERATOR = re.compile(r"(?i)(?<!\S)(?:site|inurl|intitle|filetype|ext):\S*")
_STEM = 5
# The sounds of Cyrillic and Greek consonants in Latin letters; a vowel gives nothing.
_CONSONANTS = dict(
    zip(
        "бвгґджзклмнпрстфхцчшщ" "βγδζθκλμνξπρσςτφχψ",
        ("b", "v", "", "", "d", "z", "z", "k", "l", "m", "n", "p", "r", "s", "t", "f", "k", "c",
         "c", "s", "s", "v", "", "d", "z", "t", "k", "l", "m", "n", "ks", "p", "r", "s", "s",
         "t", "f", "k", "ps"),
        strict=True,
    )
)  # fmt: skip
# Spellings that romanizations disagree on, reduced to one letter each.
_DIGRAPHS = (("shch", "s"), ("sch", "s"), ("tch", "c"), ("ch", "c"), ("sh", "s"), ("zh", "z"),
             ("kh", "k"), ("ts", "c"), ("tz", "c"), ("cz", "c"), ("sz", "s"), ("ph", "f"),
             ("th", "t"), ("ck", "k"), ("w", "v"), ("x", "ks"), ("q", "k"))  # fmt: skip
# Vowels, and the letters romanizations disagree on: the Cyrillic ghe is g or h, the short i
# and yi are y, j or i.
_WEAK = frozenset("aeiouyjhg")


def content_terms(query: str) -> tuple[str, ...]:
    """The query's words that can name what it is about."""
    words = tokens(_OPERATOR.sub(" ", query))
    return tuple(dict.fromkeys(w for w in words if len(w) >= 4 or unspaced(w)))


def skeleton(word: str) -> str:
    """A word's consonants in Latin letters, the same across romanizations."""
    latin = "".join(_CONSONANTS.get(c, c) for c in fold(word))
    for spelling, letter in _DIGRAPHS:
        latin = latin.replace(spelling, letter)
    kept = [c for c in latin if "a" <= c <= "z" and c not in _WEAK]
    return "".join(c for i, c in enumerate(kept) if not i or kept[i - 1] != c)


def _address_words(url: str) -> list[str]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    with suppress(UnicodeError):
        host = host.encode("ascii").decode("idna")  # xn-- labels in their own script
    return tokens(f"{host} {unquote(parts.path)} {unquote(parts.query)}".replace("_", " "))


class _Words:
    """One result's words: its title, snippet and address."""

    def __init__(self, raw: RawResult) -> None:
        address = _address_words(raw.url)
        self.words = frozenset(tokens(f"{raw.title} {raw.content}")) | frozenset(address)
        self.skeletons = frozenset(s for s in map(skeleton, address) if len(s) >= 3)

    def share(self, term: str) -> bool:
        if unspaced(term):
            return term in self.words
        stem = term[:_STEM]
        if any(word.startswith(stem) for word in self.words):
            return True
        shape = skeleton(term)
        return len(shape) >= 3 and any(_agree(shape, other) for other in self.skeletons)


def _agree(one: str, other: str) -> bool:
    size = min(4, len(one), len(other))
    return size >= 3 and one[:size] == other[:size]


def on_topic(terms: Sequence[str], raw: RawResult) -> bool:
    words = _Words(raw)
    return any(words.share(term) for term in terms)


def _own(item: EngineList) -> Iterable[RawResult]:
    # SearXNG answers an engine name it does not know with its default engines (fusion.py).
    return (raw for raw in item.results if not raw.engines or item.engine in raw.engines)


def off_topic_engines(query: str, lists: Sequence[EngineList]) -> frozenset[str]:
    """Engines whose every result shares nothing with the query, when another's results do."""
    terms = content_terms(query)
    if not terms:
        return frozenset()
    topical = {
        item.engine: any(on_topic(terms, raw) for raw in results)
        for item in lists
        if (results := tuple(_own(item)))
    }
    if not any(topical.values()):
        return frozenset()
    return frozenset(engine for engine, shares in topical.items() if not shares)


def topical_first(
    ordered: Sequence[FusedResult], off_topic: frozenset[str]
) -> tuple[FusedResult, ...]:
    """The same order, with every page an off-topic engine listed moved below the rest."""
    aside = [any(engine in off_topic for engine, _ in item.ranks) for item in ordered]
    return (
        *(item for item, moved in zip(ordered, aside, strict=True) if not moved),
        *(item for item, moved in zip(ordered, aside, strict=True) if moved),
    )
