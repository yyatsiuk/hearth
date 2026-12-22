"""The kind of answer a question names, where its words alone cannot find it: a date or a year."""

import re

MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?"
    r"|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
# Spanish reference pages spell out full dates with a preposition on either side of the month.
_SPANISH_DATE = (
    r"\d{1,2} de (?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|"
    r"octubre|noviembre|diciembre) de [12]\d{3}"
)
DATE = re.compile(
    rf"\b(?:{MONTH}\.? (?:\d{{4}}|\d{{1,2}})|\d{{1,2}}[ -]{MONTH}|"
    rf"{_SPANISH_DATE}|\d{{4}}-\d{{2}}-\d{{2}})\b",
    re.I,
)
_FULL_DATE = re.compile(
    rf"\b(?:{MONTH}[ .-]+\d{{1,2}}(?:st|nd|rd|th)?,? [12]\d{{3}}|"
    rf"\d{{1,2}}[- ]{MONTH}[- ,]+[12]\d{{3}}|{_SPANISH_DATE}|"
    r"[12]\d{3}-\d{2}-\d{2})\b",
    re.I,
)
_YEAR = re.compile(r"\b[12]\d{3}\b")

DATE_REQUEST = re.compile(
    r"\bwhen\b|\b(?:what|which)\s+(?:(?:was|is|were|are)\s+the\s+)?(?:exact\s+)?"
    r"(?:date|month|day|year)\b(?:[,\s]+(?:and\s+)?(?:date|month|day|year)\b)*"
    r"|\bdate\s*\(day[,\s]+month[,\s]+(?:and\s+)?year\)",
    re.I,
)
# A search query names the wanted value by its noun: "first flight date", "founded year",
# "year of the merger". "By year", "of the year", "fiscal year" and "to date" ask for none.
_NARROWING = (
    "by per to of the a an this that each every last next one first new past same "
    "fiscal financial tax calendar school academic"
)
_NOT_ASKED_AFTER = "".join(rf"(?<!\b{word} )" for word in _NARROWING.split())
_NOUN_REQUEST = re.compile(
    _NOT_ASKED_AFTER + r"(?<![\w-])(?:date|year)(?![\w-])"
    r"(?=\s+of\b|\s*(?:[?.;,)]|$)|\s+(?:founded|established|released|published|opened)\b)",
    re.I,
)
# A question word of another kind asks the question; the noun only narrows its subject.
_OTHER_QUESTION = re.compile(r"\b(?:who|whom|whose|where|why|how|which)\b", re.I)
_INTERROGATIVE = r"\b(?:what|which|where|who|how|why)\b"


def date_pattern(question: str) -> re.Pattern[str] | None:
    """What the asked date, month or year looks like, or None when the question asks for none."""
    # In "when installing ..., which file ...?" the clause after the comma asks
    # the question. "What happens when ...?" likewise asks for an outcome.
    clause = re.split(r",\s*(?=" + _INTERROGATIVE + ")", question, flags=re.I)[-1]
    match = DATE_REQUEST.search(clause)
    if match:
        spec = match[0].lower()
        if spec == "when" and re.search(_INTERROGATIVE, clause[: match.start()], re.I):
            return None
    elif _OTHER_QUESTION.search(question) or not (match := _NOUN_REQUEST.search(question)):
        return None
    else:
        spec = match[0].lower()
    if "day" in spec or "date" in spec or spec == "when":
        return _FULL_DATE
    return DATE if "month" in spec else _YEAR


# Internal matcher feature for a date of the requested granularity, never displayed.
DATE_TERM = "calendarvalue"
