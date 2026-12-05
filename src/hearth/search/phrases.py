"""Keep listings that show every requested phrase ahead of partial matches."""

import re
import unicodedata
from collections.abc import Sequence
from itertools import groupby
from urllib.parse import unquote

from hearth.models import SearchResult
from hearth.text.words import fold, script_words, unspaced

# Pair the delimiters so a dangling or empty quote cannot consume the next phrase.
_PAIRS = ('""', "«»", "„“", "“”", "‘’", "「」", "『』")  # noqa: RUF001 - literal quote pairs
_QUOTED = re.compile("|".join(f"{pair[0]}([^{pair[1]}]*){pair[1]}" for pair in _PAIRS))


def has_quoted_pair(text: str) -> bool:
    return _QUOTED.search(text) is not None


def _separator(char: str) -> bool:
    return char.isspace() or unicodedata.category(char).startswith("P")


def _fold_phrase(text: str) -> str:
    text = fold(text)
    parts = []
    end = 0
    for separator, chars in groupby(text, _separator):
        part = "".join(chars)
        start, end = end, end + len(part)
        # Keep leading/trailing punctuation literal, including the # in a quoted "C#".
        parts.append(" " if separator and start and end < len(text) else part)
    return " ".join("".join(parts).split())


def patterns(query: str, *, min_words: int = 1) -> tuple[re.Pattern[str], ...]:
    texts = []
    for match in _QUOTED.finditer(query):
        if match.start() and query[match.start() - 1] == "-":
            continue
        text = _fold_phrase("".join(match.groups(default="")))
        if text:
            texts.append(text)
    if (
        min_words > 1
        and len({w for text in texts for w in script_words(text, pairs=True)}) < min_words
    ):
        return ()
    phrases = []
    for phrase in texts:
        # A continuous Japanese title can contain the exact phrase inside a longer run.
        left = r"(?<!\w)" if phrase[0].isalnum() and not unspaced(phrase[0]) else ""
        right = r"(?!\w)" if phrase[-1].isalnum() and not unspaced(phrase[-1]) else ""
        phrases.append(re.compile(left + re.escape(phrase) + right))
    return tuple(phrases)


def missing(phrases: Sequence[re.Pattern[str]], title: str, snippet: str, url: str) -> bool:
    fields = (title, snippet, unquote(url))
    # Keep literal field matches too, e.g. a query ending in "#" inside a longer title.
    folded = tuple(_fold_phrase(field) for field in fields) + tuple(fold(field) for field in fields)
    return any(not any(p.search(field) for field in folded) for p in phrases)


def prefer_phrases(query: str, rows: tuple[SearchResult, ...]) -> tuple[SearchResult, ...]:
    phrases = patterns(query)
    if not phrases:
        return rows
    return tuple(sorted(rows, key=lambda r: missing(phrases, r.title, r.snippet, r.url)))
