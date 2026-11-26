"""The words titles, employers and features are compared on.

Titles are compared word by word after folding common spellings ("Back-End", "Sr.",
"Information Technology"), so "senior backend engineer" finds "Sr. Software Engineer,
Back-End" and not "Backend Engineer". Features are whole words or phrases: "AI" is not
found inside "OpenAI".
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
)
_ABBREVIATIONS = {
    "sr": "senior",
    "snr": "senior",
    "jr": "junior",
    "eng": "engineer",
    "engr": "engineer",
    "mgr": "manager",
    "dev": "developer",
    "swe": "engineer",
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
    return tuple(_ABBREVIATIONS.get(w, w) for w in re.findall(r"[a-z0-9]+", folded))


def query_words(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(w for w in words(query) if w not in _STOP))


def title_matches(query: str, title: str) -> bool:
    have = set(words(title))
    wanted = query_words(query)
    return bool(wanted) and all(w in have for w in wanted)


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
