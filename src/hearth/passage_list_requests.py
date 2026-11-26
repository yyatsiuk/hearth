"""What a question asks for when it asks for a list: "top 10 holdings", "list of topics"."""

import re
from collections.abc import Callable

type Words = Callable[[str], tuple[str, ...]]

# "top 10 holdings", "5 largest banks", "list of topics", "topics list", "all fees": the
# question asks for rows of a list, not for a row named "10" (stockanalysis.com, VTI).
_WORD = r"[^\W\d_]+"
_NOUNS = rf"((?:{_WORD}[ \t]*){{1,2}}(?:(?:and|or)[ \t]+(?:{_WORD}[ \t]*){{1,2}})?)"
_COUNTED = (
    re.compile(
        rf"\b(?:top|first|largest|biggest|leading|highest|lowest)\s+(\d{{1,3}})\s+({_WORD})"
    ),
    re.compile(rf"\b(\d{{1,3}})\s+(?:largest|biggest|top|leading|highest|lowest)\s+({_WORD})"),
)
_LISTED = (
    re.compile(rf"\b(?:list|table) of\s+(?:the\s+|all\s+)?{_NOUNS}"),
    re.compile(rf"\b({_WORD})\s+lists?\b"),
    re.compile(rf"\b(?:all|every)\s+(?:the\s+)?{_NOUNS}"),
)
# A table named by its number ("Table 3") is asked for whole.
TABLE_NUMBER = re.compile(r"\btable\s+([a-z]?\d+[a-z]?)\b")


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") and len(word) > 3 else word


def nouns(text: str, words: Words) -> frozenset[str]:
    """The words of a text, singular, without numbers."""
    return frozenset(_singular(w) for w in words(text) if not w.isdecimal())


def list_request(raw: str, words: Words) -> tuple[int | None, frozenset[str], frozenset[str]]:
    """The count asked for, the noun it counts and every noun that names a list."""
    count, counted = None, frozenset[str]()
    listed = frozenset(f"table {m[1]}" for m in TABLE_NUMBER.finditer(raw))
    for pattern in _COUNTED:
        for match in pattern.finditer(raw):
            count = count or int(match[1])
            counted |= nouns(match[2], words)
    for pattern in _LISTED:
        for match in pattern.finditer(raw):
            listed |= nouns(match[1], words)
    return count, counted, counted | listed
