"""Words a question names literally: found where the page has them, or stated absent.

A question of one or two words, a quoted phrase, or a name, code or number inside a longer
question is something the caller expects to see. Ranked passages could not say whether
such a word was on the page: "Wicked" on a 201,848-character Fandango listing came back as
"Nothing matched" with a map of headings, and "Submitted on" on an arXiv page the same way
(2026-11-26). The reply now says which of these words the text read does not contain.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from hearth.passage_blocks import Block

_QUOTED = re.compile(r'"([^"\n]+)"|\u201c([^\u201d\n]+)\u201d')
_TOKEN = re.compile(r"[^\W_]+(?:[-./'\u2019][^\W_]+)*")
_STOP = frozenset(
    ("a", "an", "the", "of", "for", "is", "are", "was", "were", "be", "does", "do", "did",
     "how", "what", "which", "when", "where", "who", "why", "at", "on", "in", "and", "or",
     "by", "to", "with", "from", "as", "per", "vs", "versus", "it", "its", "this", "that",
     "there", "can", "could", "should", "would", "will", "my", "your", "me", "i", "s",
     "show", "list", "find", "get", "give", "tell")
)  # fmt: skip
_LINK_TARGET = re.compile(r"\]\([^()\s]*(?:\([^()\s]*\)[^()\s]*)*\)")
_ESCAPE = re.compile(r"\\([^\w\s])")
_WORDS = re.compile(r"[^\W_]+")
_MAX_SHOWN = 6
_SHORT_WORDS = 2
_LITERAL_BLOCKS = 40


@dataclass(frozen=True, slots=True)
class Asked:
    """The literal terms of a question and whether they are all it asks."""

    terms: tuple[str, ...]
    whole: bool  # a question of one or two words: nothing else to look for


def text_read(markdown: str) -> str:
    """The page's words as a reader sees them: link labels kept, their addresses dropped."""
    return _ESCAPE.sub(r"\1", _LINK_TARGET.sub("]", markdown))


def _content(words: Sequence[str]) -> list[str]:
    return [w for w in words if w.casefold() not in _STOP]


def distinctive(word: str) -> bool:
    # A code or number ("I-140", "1726"), a ticker or acronym ("MRVL"), or a name
    # ("Seattle", "MongoDB"): words a page either prints or does not.
    letters = [c for c in word if c.isalpha()]
    if any(c.isdigit() for c in word):
        return len(word) >= 3
    if len(letters) >= 2 and all(c.isupper() for c in letters):
        return True
    return len(word) >= 3 and word[0].isupper() and any(c.islower() for c in word[1:])


def asked_terms(query: str) -> Asked:
    quoted = tuple(p for m in _QUOTED.finditer(query) if (p := (m[1] or m[2]).strip()))
    words = _content(_TOKEN.findall(_QUOTED.sub(" ", query)))
    if not quoted and 0 < len(words) <= _SHORT_WORDS:
        return Asked(tuple(dict.fromkeys(words)), True)
    keys = [w for w in words if distinctive(w)]
    return Asked(tuple(dict.fromkeys((*quoted, *keys))), False)


def named_words(query: str) -> frozenset[str]:
    """The question's words written as names, codes or numbers, folded to lower case."""
    tokens = _TOKEN.findall(_QUOTED.sub(" ", query))
    # A short number after a name is part of it: "Town 7", "Terminal 3".
    found = [
        w
        for i, w in enumerate(tokens)
        if distinctive(w) or (w.isdecimal() and i and distinctive(tokens[i - 1]))
    ]
    return frozenset(part for w in found for part in _WORDS.findall(w.casefold()))


def _words(text: str) -> str:
    # Punctuation is not part of a phrase: "type 'datetime' is" prints "type datetime is".
    return " " + " ".join(_WORDS.findall(text.casefold())) + " "


def _pattern(term: str) -> re.Pattern[str]:
    parts = (re.escape(p) for p in _WORDS.findall(term))
    return re.compile(r"(?<![^\W_])" + r"[\W_]+".join(parts) + r"(?![^\W_])", re.I)


def terms_pattern(terms: Sequence[str]) -> re.Pattern[str] | None:
    """Any of the terms, as `absent_terms` and `literal_blocks` match them."""
    return re.compile("|".join(_pattern(t).pattern for t in terms), re.I) if terms else None


def absent_terms(markdown: str, asked: Asked) -> tuple[str, ...]:
    if not asked.terms:
        return ()
    text = _words(text_read(markdown))
    return tuple(t for t in asked.terms if _words(t) not in text)


def absent_line(absent: Sequence[str], asked: Asked, query: str, words: int) -> str:
    """One plain line naming what the text read does not contain."""
    # A short question none of whose words is there is named as it was asked.
    named = [query.strip()] if asked.whole and set(absent) == set(asked.terms) else absent
    shown = ", ".join(f'"{t}"' for t in named[:_MAX_SHOWN])
    more = f" and {len(named) - _MAX_SHOWN} more" if len(named) > _MAX_SHOWN else ""
    return f"the text read ({words:,} words) does not contain {shown}{more}."


def literal_blocks(page: Sequence[Block], terms: Sequence[str]) -> tuple[int, ...]:
    """Blocks whose text holds a literal term, captions and link labels included.

    A term only in headings is left to the page map, which lists them; a heading is not
    a reason to show the furniture below it.
    """
    pattern = terms_pattern(terms)
    if pattern is None:
        return ()
    found = (i for i, block in enumerate(page) if pattern.search(text_read(block.text)))
    return tuple(found)[:_LITERAL_BLOCKS]
