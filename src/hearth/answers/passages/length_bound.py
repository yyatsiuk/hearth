"""A length question names a subject; the page can state its bound in characters or columns."""

import re

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.budget import Budget
from hearth.output.sections import strip_links
from hearth.search.words import tokens

_MAXIMUM = re.compile(r"\b(?:max(?:imum)?|limit)\b", re.I)
_LENGTH = re.compile(r"\blength\b", re.I)
_QUANTITY = re.compile(r"\b\d+\s+(?:chars?|characters?|columns?)\b", re.I)
_MEASURE = re.compile(
    r"\b(?:limit(?:ed)?|maximum|at most|up to)\b[^.!?;\n\d]*?\b\d+\s+(?:characters?|columns?)\b",
    re.I,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")
_REFERENCE = re.compile(r"\b(?:this|that) limit\b", re.I)
_NEGATED = re.compile(r"\b(?:no|not|never|without)\b", re.I)
_QUESTION = frozenset({"max", "maximum", "allowed", "limit", "length"})


def asks_length_bound(query: str) -> bool:
    return bool(_LENGTH.search(query) and _MAXIMUM.search(query))


def _subject(query: str) -> re.Pattern[str] | None:
    words = [w for w in tokens(query) if w not in _QUESTION]
    if not words:
        return None
    phrase = r"\s+".join(re.escape(w) for w in words)
    return re.compile(r"\b" + phrase + r"s?\b", re.I)


def _states_bound(block: Block, subject: re.Pattern[str]) -> bool:
    if block.kind != "prose":
        return False
    text = strip_links(block.text)
    if len(set(_QUANTITY.findall(text.casefold()))) != 1:
        return False
    sentences = _SENTENCE.split(text)
    for i, sentence in enumerate(sentences):
        if not _MEASURE.search(sentence) or _NEGATED.search(sentence):
            continue
        if subject.search(sentence):
            return True
        # A following sentence can explicitly identify what exceeds "this limit".
        if any(subject.search(s) and _REFERENCE.search(s) for s in sentences[i + 1 :]):
            return True
    return False


def missing_bound(page: tuple[Block, ...], query: str, shown: str, limit: int) -> tuple[int, ...]:
    # The existing reading may give the number in another form ("up to 160 chars").
    # A different numeric claim is never reason enough to displace that reading.
    if _QUANTITY.search(shown) or not (subject := _subject(query)):
        return ()
    matches = tuple(i for i, block in enumerate(page) if _states_bound(block, subject))
    if len(matches) != 1 or not Budget(page, limit).add(*matches):
        return ()
    # A modifier changes the subject: "archived labels" does not set the limit for all labels.
    general = re.compile(
        r"(?:^|\b(?:all|any|each|every|single|limit|a|an|the)\s+)" + subject.pattern, re.I
    )
    return matches if _states_bound(page[matches[0]], general) else ()
