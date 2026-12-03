"""Question vocabulary and evidence of the requested answer format."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from hearth.search.words import script_words
from hearth.text.match_text import compatible

_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?"
    r"|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
# Spanish reference pages spell out full dates with a preposition on either side of the month.
_SPANISH_DATE = (
    r"\d{1,2} de (?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|"
    r"octubre|noviembre|diciembre) de [12]\d{3}"
)
_DATE = re.compile(
    rf"\b(?:{_MONTH}\.? (?:\d{{4}}|\d{{1,2}})|\d{{1,2}}[ -]{_MONTH}|"
    rf"{_SPANISH_DATE}|\d{{4}}-\d{{2}}-\d{{2}})\b",
    re.I,
)


_DATE_REQUEST = re.compile(
    r"\bwhen\b|\b(?:what|which)\s+(?:(?:was|is|were|are)\s+the\s+)?(?:exact\s+)?"
    r"(?:date|month|day|year)\b(?:[,\s]+(?:and\s+)?(?:date|month|day|year)\b)*"
    r"|\bdate\s*\(day[,\s]+month[,\s]+(?:and\s+)?year\)",
    re.I,
)


def answer_signal(
    asked: str, wants_date: bool, text: str, place: Callable[[str], bool] | None = None
) -> float:
    # An engine sometimes quotes the question verbatim with no answer after it.
    visible = words(text)
    _, echo, tail = visible.rpartition(asked) if asked else ("", "", "")
    if echo and (not tail or (len(tail.split()) <= 2 and re.search(r'\?["}\]]', text))):
        return 0.15
    if wants_date and _DATE.search(text):
        return 1.5
    if place and place(text):
        return PLACE_SIGNAL
    return 1.0


# "In which place/town/village ...", "where did ...": the answer is a place name. Answers
# eval 2026-11-19 (news): at 1,000-1,200 characters the reply quoted "a van veered off a
# mountain road in Nepal" and left out the same words with "in Bhimphedi", the place asked.
_PLACE_REQUEST = re.compile(
    r"\bwhere\b|\b(?:which|what)\s+(?:[a-z]+\s+)?(?:place|town|city|village|country|district|"
    r"region|province|state|county|municipality|neighbou?rhood|island|area|location)\b",
    re.I,
)
# A capitalised name after a preposition of place, e.g. "veered off the road in Bhimphedi".
_PLACE_NAME = re.compile(r"\b(?i:in|at|near|outside)\s+(?:the\s+)?((?:[A-Z][\w'\u2019-]+\s?)+)")
_NOT_PLACES = re.compile(
    rf"^(?:{_MONTH}|(?:mon|tues|wednes|thurs|fri|satur|sun)day|the|a|an|this|that|its|his|her)$",
    re.I,
)
PLACE_TERM = "placevalue"
PLACE_SIGNAL = 1.5


def _place_pattern(question: str) -> Callable[[str], bool] | None:
    if not _PLACE_REQUEST.search(question):
        return None
    known = set(words(question).split())

    def names_a_place(text: str) -> bool:
        for match in _PLACE_NAME.finditer(text):
            name = [w for w in words(match[1]).split() if not _NOT_PLACES.match(w)]
            if name and not set(name) <= known:
                return True
        return False

    return names_a_place


def words(text: str) -> str:
    # A script without spaces is read in character pairs and a Hindi word keeps its vowel
    # signs, so a quoted sentence or an echoed question is found in any script.
    return " ".join(script_words(compatible(text).casefold(), pairs=True))


VERSION = re.compile(r"\bv?\d+\.\d+(?:\.\d+)+(?:\b|[-+])", re.I)
_RELEASE = re.compile(r"\b(?:version|release)\b", re.I)


@dataclass(frozen=True)
class Question:
    query: str
    normalize: Callable[[str], str]
    asked: str
    date: bool
    release: bool
    flags: frozenset[str]
    place: Callable[[str], bool] | None = None


def flags(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"(?<![\w-])--\w+(?:[.-]\w+)*", text))


def _date_pattern(question: str) -> re.Pattern[str] | None:
    # In "when installing ..., which file ...?" the clause after the comma asks
    # the question. "What happens when ...?" likewise asks for an outcome.
    interrogative = r"\b(?:what|which|where|who|how|why)\b"
    clause = re.split(r",\s*(?=" + interrogative + ")", question, flags=re.I)[-1]
    match = _DATE_REQUEST.search(clause)
    if not match:
        return None
    spec = match[0].lower()
    if spec == "when" and re.search(interrogative, clause[: match.start()], re.I):
        return None
    if "day" in spec or "date" in spec or spec == "when":
        return re.compile(
            rf"\b(?:{_MONTH}[ .-]+\d{{1,2}}(?:st|nd|rd|th)?,? [12]\d{{3}}|"
            rf"\d{{1,2}}[- ]{_MONTH}[- ,]+[12]\d{{3}}|{_SPANISH_DATE}|"
            r"[12]\d{3}-\d{2}-\d{2})\b",
            re.I,
        )
    if "month" in spec:
        return _DATE
    return re.compile(r"\b[12]\d{3}\b")


def _inflections(query: str) -> re.Pattern[str] | None:
    # Limit inflection matching to words already in this question.
    roots = []
    for term in re.findall(r"\b[a-z]{4,}\b", query.lower()):
        if term.endswith("ied"):
            stem = term[:-3] + "y"
        elif term.endswith("ed") and len(term) >= 6:
            stem = term[:-2]
        elif term.endswith("ing") and len(term) >= 7:
            stem = term[:-3]
        elif term.endswith("s") and not term.endswith("ss"):
            stem = term[:-1]
        else:
            stem = term
        if len(stem) >= 4:
            roots.append(stem.removesuffix("e") if len(stem) > 4 else stem)
    if not roots:
        return None
    alternatives = "|".join(sorted(set(roots), key=lambda t: (-len(t), t)))
    return re.compile(r"\b(?:" + alternatives + r")(?:e|es|s|ed|ing|ion|ions)?\b", re.I)


# Internal matcher feature for a date of the requested granularity, never displayed.
DATE_TERM = "calendarvalue"


def parse(question: str) -> Question:
    question = compatible(question)
    date = _date_pattern(question)
    query = _DATE_REQUEST.sub(" ", question, count=1)
    # Request scaffolding is often rarer in reference prose than the subject itself.
    query = re.sub(
        r"(?i)\b(?:was|were|been|has|have|had|how many|(?:first and last )?name of|"
        r"known for|other than)\b",
        " ",
        query,
    )
    inflections = _inflections(query)
    place = _place_pattern(question)

    def normalize(text: str) -> str:
        text = compatible(text)
        lexical = inflections.sub(_stem_match, text) if inflections else text
        lexical += " " + DATE_TERM if date and date.search(text) else ""
        return lexical + (" " + PLACE_TERM if place and place(text) else "")

    query = normalize(query) + (" " + DATE_TERM if date else "")
    query += " " + PLACE_TERM if place else ""
    return Question(
        query,
        normalize,
        words(question),
        bool(date),
        bool(_RELEASE.search(question)),
        flags(question),
        place,
    )


def _stem_match(match: re.Match[str]) -> str:
    return re.sub(r"(?:ing|ed|es|s|e)$", "", match[0].lower())


def follow_up(question: str) -> str:
    """A second explicit question may ask for a different fact about the first answer."""
    parts = re.split(
        r"\band\s+(?=(?:(?:in|at|from|under)\s+)?(?:who|what|which|how|where|when)\b)",
        question,
        maxsplit=1,
        flags=re.I,
    )
    # A list ending in "and which other town?" asks only one question.
    if len(parts) == 2 and re.search(r"\b(?:who|what|which|how|where|when)\b", parts[0], re.I):
        return parts[1]
    return ""
