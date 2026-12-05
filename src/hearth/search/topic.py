"""Whether an engine's answer is about the query at all. Pure functions of their input.

An engine can answer with pages that share nothing with the question and still report
itself healthy. Measured 2026-11-30: under SearXNG's English default, yahoo answered
questions in Ukrainian, Russian, Greek, Japanese, Korean, Arabic, Hebrew, German and
Polish with ten unrelated pages each (the Russian and Polish ones with pages about their
first word, "как" and "jak"), and 4 of 15 English questions too, while duckduckgo web
answered all of them on topic. Asked for every language, it still answered Chinese,
Japanese, Korean and Ukrainian queries with ten unrelated pages each (measured 2026-12-01).

An engine is off-topic when none of its listings shows enough evidence for the query
while another engine's does; pages returned only by off-topic engines are left
out, while any page an on-topic engine also returned stays where it is. When no engine is
on topic nothing is left out: the words may stand only inside the pages. Only words that
can name a topic count: four or more letters (counting NFD base letters, so a
two-syllable Hangul word such as "여권" or
"교체" counts as 4-5 jamo letters while combining vowel marks do not inflate short words,
and "как", "jak" and "für" still do not count), or a character pair of a script written
without spaces. A word matches a result's word with the same first five letters
(inflections: "термопасту", "термопаста"), and an address word whose consonants agree with
it, so an address written in Latin letters for a Cyrillic or Greek name
("antigraviyni-plivki", "mousakas") still counts.
"""

import re
import unicodedata
from collections.abc import Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from hearth.models import SearchResult
from hearth.search.fusion import EngineList, FusedResult
from hearth.search.parsing import (
    RawResult,
    missing_phrase,
    phrase_patterns,
    site_content_words,
    site_word_match,
)
from hearth.search.same_page import merge_same_pages
from hearth.search.snippet_parts import topic_snippet
from hearth.text.words import fold, script_words, tokens, unspaced

OFF_TOPIC = "off-topic for this query"
UNCONFIRMED_TOPIC = (
    "No engine returned a listing that confirms the topic. "
    "The linked pages may still contain a match."
)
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


def _letters(word: str) -> int:
    """Count base letters in `word`: Hangul syllables decompose to 2-3 jamo; marks do not count."""
    if word.isascii():
        return len(word)
    return sum(unicodedata.category(c)[0] != "M" for c in unicodedata.normalize("NFD", word))


def content_terms(query: str) -> tuple[str, ...]:
    """The query's words that can name what it is about."""
    words = tokens(_OPERATOR.sub(" ", query))
    return tuple(dict.fromkeys(w for w in words if _letters(w) >= 4 or unspaced(w)))


def skeleton(word: str) -> str:
    """A word's consonants in Latin letters, the same across romanizations."""
    latin = "".join(_CONSONANTS.get(c, c) for c in fold(word))
    for spelling, letter in _DIGRAPHS:
        latin = latin.replace(spelling, letter)
    kept = [c for c in latin if "a" <= c <= "z" and c not in _WEAK]
    return "".join(c for i, c in enumerate(kept) if not i or kept[i - 1] != c)


def _address_words(url: str, *, split_slugs: bool) -> list[str]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    with suppress(UnicodeError):
        host = host.encode("ascii").decode("idna")  # xn-- labels in their own script
    text = f"{host} {unquote(parts.path)} {unquote(parts.query)}".replace("_", " ")
    return tokens(text.replace("-", " ") if split_slugs else text)


class _Words:
    """One result's words: its title, snippet and address."""

    def __init__(self, title: str, snippet: str, url: str, *, split_slugs: bool) -> None:
        address = _address_words(url, split_slugs=split_slugs)
        self.words = frozenset(tokens(f"{title} {snippet}")) | frozenset(address)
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


@dataclass(frozen=True)
class TopicQuery:
    terms: tuple[str, ...]
    strict: bool
    phrases: tuple[re.Pattern[str], ...]

    @classmethod
    def from_query(cls, query: str) -> "TopicQuery":
        terms = content_terms(query)
        strict = any(c.isalpha() and not c.isascii() for c in query)
        phrases = phrase_patterns(query, min_words=2 if len(terms) > 1 else 1) if strict else ()
        return cls(terms, strict, phrases)

    def matches(self, title: str, snippet: str, url: str) -> bool:
        if not self.strict:
            return shares_topic_word(self.terms, title, snippet, url)
        if self.phrases and not missing_phrase(self.phrases, title, snippet, url):
            return True
        # Several inflections of one generic word do not establish a multilingual listing's topic.
        words = _Words(title, snippet, url, split_slugs=True)
        stems = {t[:_STEM] for t in self.terms}
        matched = {t[:_STEM] for t in self.terms if words.share(t)}
        return bool(matched) and len(matched) >= min(2, len(stems))


def shares_topic_word(terms: Sequence[str], title: str, snippet: str, url: str) -> bool:
    words = _Words(title, snippet, url, split_slugs=False)
    return any(words.share(term) for term in terms)


def _own(item: EngineList) -> Iterable[RawResult]:
    # SearXNG answers an engine name it does not know with its default engines (fusion.py).
    return (raw for raw in item.results if not raw.engines or item.engine in raw.engines)


@dataclass(frozen=True)
class TopicCheck:
    off_topic: frozenset[str] = frozenset()
    warnings: tuple[str, ...] = ()


def check_topic(query: str, lists: Sequence[EngineList]) -> TopicCheck:
    topic = TopicQuery.from_query(query)
    if not topic.terms and not topic.phrases:
        return TopicCheck()
    topical = {
        item.engine: any(topic.matches(raw.title, raw.content, raw.url) for raw in results)
        for item in lists
        if (results := tuple(_own(item)))
    }
    if any(topical.values()):
        return TopicCheck(frozenset(name for name, matches in topical.items() if not matches))
    # Without a positive comparison the words may occur only inside the pages. Keep the
    # listings, but make that uncertainty visible even if another engine answered empty.
    # A single-word miss already has a precise keyword notice. Make the mixed case
    # explicit when the remaining listings look plausible but another engine gave no rows.
    if (
        topic.strict
        and topical
        and len(topical) < len(lists)
        and (len(topic.terms) > 1 or topic.phrases)
    ):
        return TopicCheck(warnings=(UNCONFIRMED_TOPIC,))
    return TopicCheck()


def off_topic_engines(query: str, lists: Sequence[EngineList]) -> frozenset[str]:
    return check_topic(query, lists).off_topic


def only_off_topic(item: FusedResult, off_topic: frozenset[str]) -> bool:
    """True when every engine that listed this page was off-topic for the query."""
    return (
        bool(off_topic)
        and bool(item.ranks)
        and all(engine in off_topic for engine, _ in item.ranks)
    )


def keep_on_topic(
    ordered: Sequence[FusedResult], off_topic: frozenset[str]
) -> tuple[tuple[FusedResult, ...], tuple[FusedResult, ...]]:
    """Split `ordered` into kept pages and distinct pages only off-topic engines returned.

    Same-page aliases are merged with on-topic listings ahead of off-topic ones so an
    on-topic engine's title, snippet and slot win when both listed aliases of one page,
    and distinct left-out pages are counted once.
    """
    if not off_topic:
        return merge_same_pages(ordered), ()
    kept_raw = tuple(item for item in ordered if not only_off_topic(item, off_topic))
    aside_raw = tuple(item for item in ordered if only_off_topic(item, off_topic))
    merged = merge_same_pages((*kept_raw, *aside_raw))
    kept = tuple(item for item in merged if not only_off_topic(item, off_topic))
    omitted = tuple(item for item in merged if only_off_topic(item, off_topic))
    return kept, omitted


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
