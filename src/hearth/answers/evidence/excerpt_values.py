"""A read page keeps showing what its search excerpt told.

A result's excerpt is printed only while its page has no passage of its own. Once the page is
read, the passages chosen from it replace the excerpt, even when they lack a name, number or
date the excerpt held. The page's own line holding it is then shown too. A value the page
does not hold is never shown: the excerpt may be older than the page.
"""

import re

from hearth.answers.evidence.pack import _Pack

_WORD = re.compile(r"\w+")
# A name (a capitalized word) or a number.
_VALUE = re.compile(r"\b(?:[A-Z][\w'-]{2,}|\d[\d,.:]*\d|\d)\b")
_EXCERPT_PART = re.compile(r"(?<=[.!?])\s+|…|\.{3,}| · ")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_COMMON = frozenset(
    _WORD.findall(
        "a an the of in on at to for and or is was were are be by from with that this what when "
        "who which where how did does"
    )
)
MAX_LINES = 2
LINE_CHARS = 200
# A part of an excerpt is about the question, and a page line about the same thing as the
# excerpt, when they share this many words.
QUESTION_WORDS = 2
EXCERPT_WORDS = 3


def _words(text: str) -> frozenset[str]:
    return frozenset(_WORD.findall(text.casefold())) - _COMMON


def excerpt_values(snippet: str, question: str) -> frozenset[str]:
    """Names and numbers of the excerpt's sentences about the question, not asked with it."""
    asked = _words(question)
    found: set[str] = set()
    for part in _EXCERPT_PART.split(snippet):
        if len(_words(part) & asked) < QUESTION_WORDS:
            continue
        for match in _VALUE.finditer(part):
            value = match[0]
            # A capital that opens a sentence does not make a name.
            if value[0].isalpha() and not match.start():
                continue
            if (own := _words(value)) and not own <= asked:
                found.add(value)
    return frozenset(found)


def _holds(text: str, value: str) -> bool:
    """Whether `text` states the value itself: 1842 is not in 18420 or 1842.5."""
    if value not in text:
        return False
    # The value leads the pattern, so the search skips to where it occurs.
    literal = re.escape(value)
    return bool(re.search(rf"{literal}(?<!\w{literal})(?!\w|[.,]\d)", text))


def page_line(page: str, values: frozenset[str], excerpt: str) -> str:
    """The page's line that holds most of the values and is closest to the excerpt, or ""."""
    told = _words(excerpt)
    best: tuple[int, int] = (0, 0)
    line = value = ""
    # Only the paragraphs that mention a value are cut into sentences.
    near = (text for text in page.split("\n") if any(v in text for v in values))
    for part in (part for text in near for part in _SENTENCE_END.split(text)):
        held = [v for v in sorted(values) if _holds(part, v)]
        if not held:
            continue
        shared = len(_words(part) & told)
        if shared >= EXCERPT_WORDS and (len(held), shared) > best:
            best, line, value = (len(held), shared), part.strip(" |"), held[0]
    line = " ".join(line.split())
    if len(line) <= LINE_CHARS:
        return line
    start = max(0, line.find(value) - LINE_CHARS // 2)
    return f"… {line[start : start + LINE_CHARS].strip()} …"


def _missing_lines(pack: _Pack) -> dict[int, str]:
    """For sources shown by passages alone: a line for the excerpt values the reply lacks."""
    shown = pack.body
    lines: dict[int, str] = {}
    for i, item in enumerate(pack.items):
        view = pack.views.get(i)
        if not (view and view.pieces and item.read and item.snippet) or view.snippet:
            continue
        if item.lookup or item.unrequested:
            continue
        missing = frozenset(
            v
            for v in excerpt_values(item.snippet, pack.question)
            if _holds(item.whole, v) and not _holds(shown, v)
        )
        if missing and (line := page_line(item.whole, missing, item.snippet)):
            lines[i] = item.shown(line)
            shown = f"{shown}\n{line}"
            if len(lines) == MAX_LINES:
                break
    return lines


def keep_excerpt_values(pack: _Pack) -> _Pack:
    """`pack` with a line for each excerpt value its passages left out, in the room left.

    A line never takes room from the passages: one that does not fit is not shown.
    """
    for i, line in _missing_lines(pack).items():
        pack.keep_line(i, line)
    return pack
