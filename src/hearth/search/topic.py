"""Whether an engine's answer is about the query at all. Pure functions of their input.

An engine can answer with pages that share nothing with the question and still report
itself healthy. Measured 2026-11-30: under SearXNG's English default, yahoo answered
questions in Ukrainian, Russian, Greek, Japanese, Korean, Arabic, Hebrew, German and
Polish with ten unrelated pages each (the Russian and Polish ones with pages about their
first word, "как" and "jak"), and 4 of 15 English questions too, while duckduckgo web
answered all of them on topic. Asked for every language, it still answered Chinese,
Japanese, Korean and Ukrainian queries with ten unrelated pages each (measured 2026-12-01).

An engine is off-topic for a query when none of its results shares a topic word with the
query while another engine's results do; pages returned only by off-topic engines are left
out, while any page an on-topic engine also returned stays where it is. When no engine is
on topic nothing is left out: the words may stand only inside the pages. A page that holds
every phrase the query quotes can stay among each engine's first two such pages: the
engine remains off-topic, and its other pages are still left out. Only words that
can name a topic count: four or more letters (counting NFD base letters, so a
two-syllable Hangul word such as "여권" or
"교체" counts as 4-5 jamo letters while combining vowel marks do not inflate short words,
and "как", "jak" and "für" still do not count), or a character pair of a script written
without spaces. A word matches a result's word with the same first five letters
(inflections: "термопасту", "термопаста"), and an address word whose consonants agree with
it, so an address written in Latin letters for a Cyrillic or Greek name
("antigraviyni-plivki", "mousakas") still counts.

One shared word is not enough when another engine answered the whole question. Measured
2026-12-26: yahoo answered questions of three or more topic words with ten pages about the
first word alone ("tomato blight copper spray timing" with the tomato in general). So an engine
that lists several pages, none holding more than half of three or more topic words and all
together at most two thirds, is off-topic too when another engine lists pages that hold most.
Pages in another language can each hold few of the words, but together they hold them all.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from functools import cached_property
from urllib.parse import unquote, urlsplit

from hearth.models import SearchResult
from hearth.reply_memo import per_reply, per_reply_by_identity
from hearth.search.fusion import EngineList, FusedResult
from hearth.search.parsing import RawResult, missing_phrase, site_content_words, site_word_match
from hearth.search.same_page import merge_same_pages
from hearth.search.snippet_parts import topic_snippet
from hearth.text.words import fold, script_words, tokens, unspaced

OFF_TOPIC = "off-topic for this query"
# Preserve short exact hits without letting repeated ads take all the deep reads.
PHRASE_PAGES = 2
PHRASE_KEPT = "matched the quoted text only"
_OPERATOR = re.compile(r"(?i)(?<!\S)(?:site|inurl|intitle|filetype|ext):\S*")
_STEM = 5
# An engine that answered part of the question, beside one that answered most of it.
_PART_TERMS = 3
_PART_ROWS = 5
_PART_SHARE = 1 / 2
_PART_SEEN = 2 / 3
_WHOLE_SHARE = 0.7
_WHOLE_ROWS = 2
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


def _letters(word: str) -> int:
    """Count base letters in `word`: Hangul syllables decompose to 2-3 jamo; marks do not count."""
    if word.isascii():
        return len(word)
    return sum(unicodedata.category(c)[0] != "M" for c in unicodedata.normalize("NFD", word))


@per_reply
def content_terms(query: str) -> tuple[str, ...]:
    """The query's words that can name what it is about."""
    words = tokens(_OPERATOR.sub(" ", query))
    return tuple(dict.fromkeys(w for w in words if _letters(w) >= 4 or unspaced(w)))


@per_reply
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

    def __init__(self, title: str, snippet: str, url: str) -> None:
        self._address = _address_words(url)
        self.words = frozenset(tokens(f"{title} {snippet}")).union(self._address)

    @cached_property
    def skeletons(self) -> frozenset[str]:
        return frozenset(s for s in map(skeleton, self._address) if len(s) >= 3)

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
    return matches_topic(terms, raw.title, raw.content, raw.url)


def matches_topic(terms: Sequence[str], title: str, snippet: str, url: str) -> bool:
    words = _words(title, snippet, url)
    return any(words.share(term) for term in terms)


# The rows of one engine's answer are read again each time another engine answers.
_words = per_reply(_Words)


@per_reply
def topic_share(terms: tuple[str, ...], title: str, snippet: str, url: str) -> float:
    """How much of the query's topic words one listing holds; 1.0 when the query has none."""
    if not terms:
        return 1.0
    words = _words(title, snippet, url)
    return sum(words.share(term) for term in terms) / len(terms)


def _own(item: EngineList) -> Iterable[RawResult]:
    # SearXNG answers an engine name it does not know with its default engines (fusion.py).
    return (raw for raw in item.results if not raw.engines or item.engine in raw.engines)


@per_reply_by_identity
def _any_on_topic(terms: tuple[str, ...], results: tuple[RawResult, ...]) -> bool:
    return any(on_topic(terms, raw) for raw in results)


@per_reply_by_identity
def _shares(terms: tuple[str, ...], results: tuple[RawResult, ...]) -> tuple[float, ...]:
    return tuple(topic_share(terms, raw.title, raw.content, raw.url) for raw in results)


@per_reply_by_identity
def _seen(terms: tuple[str, ...], results: tuple[RawResult, ...]) -> float:
    """How much of the question's words these listings hold together."""
    return sum(any(on_topic((term,), raw) for raw in results) for term in terms) / len(terms)


def _partial_engines(
    terms: tuple[str, ...], answers: Mapping[str, tuple[RawResult, ...]]
) -> frozenset[str]:
    """Engines that answered only part of the question, when another answered most of it."""
    # Without spaces a word is counted as several character pairs, so half of them says little.
    if len(terms) < _PART_TERMS or any(unspaced(term) for term in terms):
        return frozenset()
    shares = {engine: _shares(terms, results) for engine, results in answers.items()}
    if not any(sum(s >= _WHOLE_SHARE for s in own) >= _WHOLE_ROWS for own in shares.values()):
        return frozenset()
    return frozenset(
        engine
        for engine, own in shares.items()
        if len(own) >= _PART_ROWS
        and max(own) <= _PART_SHARE
        and _seen(terms, answers[engine]) <= _PART_SEEN
    )


def off_topic_engines(query: str, lists: Sequence[EngineList]) -> frozenset[str]:
    """Engines whose results share nothing, or only part, of a query another engine answered."""
    terms = content_terms(query)
    if not terms:
        return frozenset()
    answers = {item.engine: results for item in lists if (results := tuple(_own(item)))}
    topical = {engine: _any_on_topic(terms, results) for engine, results in answers.items()}
    # Without an on-topic engine to compare with, a miss proves nothing: the query's words
    # can stand only inside the pages (a data file's rows, a page in another language).
    if not any(topical.values()):
        return frozenset()
    nothing = frozenset(engine for engine, shares in topical.items() if not shares)
    return nothing | _partial_engines(terms, answers)


def only_off_topic(item: FusedResult, off_topic: frozenset[str]) -> bool:
    """True when every engine that listed this page was off-topic for the query."""
    return (
        bool(off_topic)
        and bool(item.ranks)
        and all(engine in off_topic for engine, _ in item.ranks)
    )


def holds_phrases(phrases: Sequence[re.Pattern[str]], title: str, snippet: str, url: str) -> bool:
    """True when the query quotes something and this listing holds every quoted phrase."""
    return bool(phrases) and not missing_phrase(phrases, title, snippet, url)


def lists_phrases(phrases: Sequence[re.Pattern[str]], item: EngineList) -> bool:
    """True when one of this engine's own results holds every quoted phrase."""
    return any(holds_phrases(phrases, raw.title, raw.content, raw.url) for raw in _own(item))


def _left_out(
    item: FusedResult, off_topic: frozenset[str], phrases: Sequence[re.Pattern[str]]
) -> bool:
    # The words that name a topic skip short ones, so an engine's exact hit for a quoted
    # "Go GC" can share nothing with the query's other words. The searcher asked for that
    # text: the page that holds it stays, and the pages beside it still go.
    result = item.result
    return only_off_topic(item, off_topic) and not holds_phrases(
        phrases, result.title, result.snippet, result.url
    )


def keep_on_topic(
    ordered: Sequence[FusedResult],
    off_topic: frozenset[str],
    phrases: Sequence[re.Pattern[str]] = (),
) -> tuple[tuple[FusedResult, ...], tuple[FusedResult, ...]]:
    """Split `ordered` into kept pages and distinct pages only off-topic engines returned.

    A page that holds every quoted phrase of the query is kept in its place even when only
    off-topic engines listed it, up to two distinct pages per such engine.

    Same-page aliases are merged with on-topic listings ahead of off-topic ones so an
    on-topic engine's title, snippet and slot win when both listed aliases of one page,
    and distinct left-out pages are counted once.
    """
    if not off_topic:
        return merge_same_pages(ordered), ()
    eligible: list[FusedResult] = []
    aside: list[FusedResult] = []
    for item in ordered:
        (aside if _left_out(item, off_topic, phrases) else eligible).append(item)
    kept: list[FusedResult] = []
    omitted: list[FusedResult] = []
    listed: Counter[str] = Counter()
    for item in merge_same_pages((*eligible, *aside)):
        if not only_off_topic(item, off_topic):
            kept.append(item)
        elif _left_out(item, off_topic, phrases):
            omitted.append(item)
        else:
            # Count aliases once. A page can qualify through any engine that listed it.
            engines = {engine for engine, _ in item.ranks}
            within = any(listed[engine] < PHRASE_PAGES for engine in engines)
            (kept if within else omitted).append(item)
            listed.update(engines)
    return tuple(kept), tuple(omitted)


def listing_word_warning(query: str, results: Sequence[SearchResult]) -> str:
    """Describe a lexical miss in the returned listings, without judging the linked pages."""
    clean = _OPERATOR.sub(" ", query)
    parts = site_content_words(clean)
    if not results:
        return ""
    # Keep a compound lookup intact: "frobnicate-tower" is not a match for "tower"
    # or "frobnicate" alone. Bare numbers such as 8271 alone cannot name its subject.
    terms = {
        w for w in tokens(clean) if w in parts or w.endswith(("+", "#")) or site_content_words(w)
    }
    if not terms:
        return ""
    for result in results:
        visible = fold(f"{result.title} {topic_snippet(result.snippet)}")
        if (
            not terms.isdisjoint(tokens(visible))
            or not terms.isdisjoint(script_words(visible, pairs=True))
            or any(len(t) == 1 and unspaced(t) and t in visible for t in terms)
        ):
            return ""
    # Preserve the stronger address check for identifier lookups (F11).
    if any(any(c.isdigit() for c in term) for term in parts) and not any(
        site_word_match(r, parts) for r in results
    ):
        return (
            "None of the query's keywords appears as a whole word in the returned titles, "
            "snippets or URLs. A linked page may still contain a match."
        )
    return "None of the query's keywords appears in the returned titles or snippets."
