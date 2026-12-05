"""Keep listings that show every requested phrase ahead of partial matches."""

import re
from collections.abc import Sequence
from urllib.parse import unquote

from hearth.models import SearchResult
from hearth.text.words import fold, script_words, unspaced

# Pair the delimiters so a dangling or empty quote cannot consume the next phrase.
_QUOTED = re.compile(r'"([^"]*)"|“([^”]*)”|«([^»]*)»')


def outside_quotes(query: str) -> str:
    return re.sub(r"(?<!\S)-\S+", " ", _QUOTED.sub(" ", query))


def patterns(query: str, *, min_words: int = 1) -> tuple[re.Pattern[str], ...]:
    texts = []
    for match in _QUOTED.finditer(query):
        if match.start() and query[match.start() - 1] == "-":
            continue
        text = " ".join(fold("".join(match.groups(default=""))).split())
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
    url = unquote(url)
    # Slugs regularly spell spaces with hyphens or underscores. Keep the literal URL too.
    fields = (title, snippet, url, re.sub("[-_]", " ", url))
    folded = tuple(" ".join(fold(field).split()) for field in fields)
    return any(not any(p.search(field) for field in folded) for p in phrases)


def prefer_phrases(query: str, rows: tuple[SearchResult, ...]) -> tuple[SearchResult, ...]:
    phrases = patterns(query)
    if not phrases:
        return rows
    return tuple(sorted(rows, key=lambda r: missing(phrases, r.title, r.snippet, r.url)))
