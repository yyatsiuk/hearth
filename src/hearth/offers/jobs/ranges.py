"""The pay a posting states for the place asked, when it states pay by place.

Read on 2026-11-26: Microsoft's postings state "The typical base pay range for this role across
the U.S." and, in the next sentence, a range for "the San Francisco Bay area and New York City
metropolitan area"; a job site's chip merged both into one range ($119,800 - $261,000) and
every Redmond row showed it. A statement names a place when a run of capitalised words in its
sentence is a place within 30 miles of the posting's city (from the Census place points); a
"U.S." or national statement is the general one. A posting city takes the statement that names
it, else the one general statement; when that leaves more than one range, the row says the
range spans several locations and shows each.
"""

import re
from urllib.parse import urlsplit

from hearth.offers.jobs.contracts import Pay, Place
from hearth.offers.jobs.pay_words import Statement, statements
from hearth.offers.jobs.places import City, miles

_NEAR_MI = 30
_GENERAL = re.compile(
    r"\b(?:across|throughout|in|within) the (?:u\.s\.|us\b|united states\b)|\bnational(?:ly)?\b"
    r"|\bu\.?s\.? (?:base|salary|pay)\b|\bannual u\.?s\.?\b",
    re.I,
)
_NAMES = re.compile(r"[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3}")
# A job site's posting page repeats its chip above the description and lists other jobs'
# pay below it (SimplyHired, 2026-11-26): the body is what lies between.
_BODY_START = re.compile(r"^#+\s*Full Job Description\s*$", re.I | re.M)
_BODY_END = re.compile(
    r"^#+\s*(?:Our Most Similar Jobs|Similar Jobs|I want to receive)", re.I | re.M
)


def body_text(source: str, url: str, markdown: str) -> str:
    """The posting's own words on a read page: a job site's chip and similar jobs left out."""
    if source != "posting_page" or "simplyhired.com" not in (urlsplit(url).hostname or ""):
        return markdown
    start = _BODY_START.search(markdown)
    text = markdown[start.end() :] if start else markdown
    end = _BODY_END.search(text)
    return text[: end.start()] if end else text


def _names(statement: Statement, city: City) -> bool:
    """The statement's sentence names the city or a place within 30 miles of it."""
    for run in _NAMES.findall(statement.sentence):
        words = run.split()
        for size in range(len(words), 0, -1):
            for i in range(len(words) - size + 1):
                name = " ".join(words[i : i + size])
                distance = miles(((name, city[1]),), city)
                if distance is not None and distance <= _NEAR_MI:
                    return True
    return False


def _for_city(bases: list[Statement], city: City) -> Statement | None:
    named = [s for s in bases if _names(s, city)]
    if named:
        return named[0]
    general = [s for s in bases if _GENERAL.search(s.sentence)]
    return general[0] if len(general) == 1 else None


def _targets(cities: tuple[City, ...], asked: Place | None) -> tuple[City, ...]:
    if asked is not None and asked.city and asked.state:
        here = (asked.city, asked.state)
        inside = tuple(c for c in cities if (d := miles((c,), here)) is not None and d <= _NEAR_MI)
        return inside or cities or (here,)
    return cities


def _distinct(bases: list[Statement]) -> list[Statement]:
    seen: dict[tuple[object, object, str], Statement] = {}
    for s in bases:
        seen.setdefault((s.pay.low, s.pay.high, s.pay.period), s)
    return list(seen.values())


def _spans(bases: list[Statement], ceiling: str | None) -> Pay:
    several = tuple(s.pay.text for s in bases)
    text = "range spans several locations: " + "; ".join(several)
    return Pay(text=text, from_posting=True, several=several, ceiling=ceiling)


def for_place(text: str, cities: tuple[City, ...], asked: Place | None) -> Pay | None:
    """The base range for the posting's place, a ceiling apart, or the ranges it spans."""
    found = statements(text)
    ceiling = next((s.pay.text for s in found if s.ceiling), None)
    bases = _distinct([s for s in found if not s.ceiling])
    if not bases:
        return Pay(text=ceiling, ceiling=ceiling, from_posting=True) if ceiling else None
    if len(bases) == 1:
        return bases[0].pay.model_copy(update={"from_posting": True, "ceiling": ceiling})
    chosen = {id(s): s for c in _targets(cities, asked) if (s := _for_city(bases, c)) is not None}
    resolved = [_for_city(bases, c) for c in _targets(cities, asked)]
    if resolved and all(r is not None for r in resolved) and len(chosen) == 1:
        (only,) = chosen.values()
        return only.pay.model_copy(update={"from_posting": True, "ceiling": ceiling})
    return _spans(bases, ceiling)
