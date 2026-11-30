"""The words titles, employers and features are compared on.

Titles are compared word by word after folding common spellings ("Back-End", "Sr.",
"Information Technology") and short forms, the same way on both sides, so "senior backend
engineer" finds "Sr. Software Engineer, Back-End" and not "Backend Engineer", and "new grad
registered nurse" finds "RN Residency Program". Features are whole words or phrases: "AI" is
not found inside "ClearAI".
"""

import re
from collections.abc import Iterable
from functools import lru_cache

_FOLDS = (
    (re.compile(r"\bback[\s-]+end\b"), "backend"),
    (re.compile(r"\bfront[\s-]+end\b"), "frontend"),
    (re.compile(r"\bfull[\s-]+stack\b"), "fullstack"),
    (re.compile(r"\bdev[\s-]+ops\b"), "devops"),
    (re.compile(r"\bmachine learning\b"), "ml"),
    (re.compile(r"\bartificial intelligence\b"), "ai"),
    (re.compile(r"\binformation technology\b"), "it"),
    (re.compile(r"\bc\+\+"), "cplusplus"),
    (re.compile(r"\bc#"), "csharp"),
    # Nursing (K2, 2026-11-26): the asks "registered nurse new graduate", "new graduate nurse"
    # and "nurse residency" matched nothing while the postings read "New Grad RN Resident",
    # "Graduate Nurse" and "RN Residency".
    (re.compile(r"\bnew[\s-]+grad(?:uate)?s?\b"), "newgrad"),
    (re.compile(r"\bregistered[\s-]+nurses?\b|\brns\b"), "rn"),
    (re.compile(r"\b(?:newgrad|graduate)\s+nurses?\b"), "newgrad rn"),
    (re.compile(r"\b(?:nurse|rn)\s+residen(?:t|ts|cy)\b"), "newgrad rn"),
    # Named in the round-2 brief; no "SWE" title was in the 2026-11-26 sample.
    (re.compile(r"\bswes?\b"), "software engineer"),
)
# A nursing "residency" is the new-graduate program ("HCA Healthcare Residency Program", K2).
# "Resident" alone is not folded: beside "RN" it was a nursing home's residents and a contract's
# "local resident" (2026-11-26); "RN Resident" and "Nurse Resident" fold above.
_NURSING_RESIDENT = frozenset(("residency",))
# Words that turn a close match's missing word around: "no new grads", "new grads not considered".
_NEGATIONS = frozenset(("no", "not", "non", "nor", "without", "ineligible"))
_NEGATION_SPAN = 3
# PM is a product, project or program manager; only the other words can say which.
_MANAGED = frozenset(("product", "project", "program"))
_ABBREVIATIONS = {
    "sr": "senior",
    "snr": "senior",
    "jr": "junior",
    "eng": "engineer",
    "engr": "engineer",
    "mgr": "manager",
    "dev": "developer",
}
# Words a person types around a title that no title needs to repeat.
_STOP = frozenset(("a", "an", "and", "or", "the", "of", "for", "in", "at", "to", "with"))
_STOP |= frozenset(("job", "jobs", "role", "roles", "position", "positions", "opening"))
_LEGAL = frozenset(("inc", "llc", "ltd", "corp", "corporation", "co", "company", "pbc", "plc"))
_LEGAL |= frozenset(("gmbh", "limited", "incorporated", "the", "technologies", "labs"))


@lru_cache(maxsize=4096)
def words(text: str) -> tuple[str, ...]:
    folded = text.casefold()
    for pattern, replacement in _FOLDS:
        folded = pattern.sub(replacement, folded)
    found = tuple(_ABBREVIATIONS.get(w, w) for w in re.findall(r"[a-z0-9]+", folded))
    if "rn" in found:
        found = tuple("newgrad" if w in _NURSING_RESIDENT else w for w in found)
    if "pm" in found and _MANAGED.intersection(found):
        found = tuple("manager" if w == "pm" else w for w in found)
    return found


def query_words(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(w for w in words(query) if w not in _STOP))


def title_matches(query: str, title: str) -> bool:
    have = set(words(title))
    wanted = query_words(query)
    return bool(wanted) and all(w in have for w in wanted)


def missing_word(query: str, title: str) -> str | None:
    """The one query word a title lacks when it holds all the others (two words or more)."""
    have = set(words(title))
    wanted = query_words(query)
    absent = [w for w in wanted if w not in have]
    return absent[0] if len(wanted) >= 2 and len(absent) == 1 else None


def holds_word(word: str, text: str) -> bool:
    """Whether the text holds the folded word with no negation within three words of it."""
    found = words(text)
    for i, w in enumerate(found):
        near = found[max(0, i - _NEGATION_SPAN) : i + _NEGATION_SPAN + 1]
        if w == word and not _NEGATIONS.intersection(near):
            return True
    return False


def _contains(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    size = len(needle)
    return any(haystack[i : i + size] == needle for i in range(len(haystack) - size + 1))


def shows(feature: str, texts: Iterable[str]) -> bool:
    """Whether any text holds the feature as whole words, in order."""
    needle = words(feature)
    return bool(needle) and any(_contains(words(text), needle) for text in texts if text)


def employer_key(name: str | None) -> str:
    return " ".join(w for w in words(name or "") if w not in _LEGAL)


def same_employer(asked: str, name: str | None) -> bool:
    """Every word of the asked employer appears in the posting's employer name."""
    wanted = employer_key(asked).split()
    have = set(employer_key(name).split())
    return bool(wanted) and all(w in have for w in wanted)


def title_key(title: str) -> str:
    return " ".join(words(title))


def slug(name: str) -> str:
    """A board token as Greenhouse, Lever and Ashby spell company names: lower, no spaces."""
    return re.sub(r"[^a-z0-9]+", "", name.casefold())
