"""How closely two Markdown readings of one page agree.

Each reading becomes a set of four-word runs (shingles). Agreement has two sides, because
the plain read can fail in two ways: it can miss what the browser read (scripts filled in
part of the page) and it can carry what the browser left out (furniture that a style sheet
hides or places in a side column). `recall` is the share of the browser's runs found in
the plain reading, `precision` the share of the plain reading's runs found in the
browser's; the agreement is the smaller of the two.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from hearth.engine.content import _CJK

SHINGLE = 4
# Link targets, image sources and Markdown syntax are not page text.
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)\s]*(?:\s+\"[^\"]*\")?\)")
_WORD = re.compile(r"[^\W_]+")


def words(markdown: str) -> tuple[str, ...]:
    text = unicodedata.normalize("NFKC", _LINK.sub(r"\1", markdown)).lower()
    # Han, Kana and Hangul are written without spaces; each character is one unit.
    text = _CJK.sub(lambda match: f" {match[0]} ", text)
    return tuple(_WORD.findall(text))


def shingles(markdown: str) -> frozenset[tuple[str, ...]]:
    tokens = words(markdown)
    if len(tokens) < SHINGLE:
        return frozenset({tokens}) if tokens else frozenset()
    return frozenset(tokens[i : i + SHINGLE] for i in range(len(tokens) - SHINGLE + 1))


@dataclass(frozen=True, slots=True)
class Agreement:
    recall: float  # share of the browser reading found in the plain one
    precision: float  # share of the plain reading found in the browser one

    @property
    def score(self) -> float:
        return min(self.recall, self.precision)


def agreement(browser_markdown: str, plain_markdown: str) -> Agreement:
    browser, plain = shingles(browser_markdown), shingles(plain_markdown)
    if not browser or not plain:
        return Agreement(0.0, 0.0)
    shared = len(browser & plain)
    return Agreement(shared / len(browser), shared / len(plain))
