"""Semantic content values shared by the distiller and Markdown emitter."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

# Han, Kana and Hangul need character units: whitespace alone marks whole articles thin.
_CJK = re.compile(
    "[\u1100-\u11ff\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff"
    "\u3131-\u318e\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff"
    "\uf900-\ufaff\uff66-\uff9d\U0001b000-\U0001b16f"
    "\U00020000-\U0002fa1f\U00030000-\U000323af]"
)


def content_units(text: str) -> int:
    """Count CJK characters individually, plus ordinary whitespace-separated words."""
    remainder, characters = _CJK.subn(" ", text)
    return characters + sum(any(char.isalnum() for char in word) for word in remainder.split())


def word_count(text: str) -> int:
    """Words as passages count them: `text.split()`, with each CJK character one word.

    The unit of `content_units`, so a passage reply's counts agree with the status line;
    text without CJK gives exactly `len(text.split())`.
    """
    remainder, characters = _CJK.subn(" ", text)
    return characters + len(remainder.split()) if characters else len(text.split())


def _word_occurrences(text: str) -> Counter[str]:
    if not _CJK.search(text):
        return Counter(text.split())
    counts = Counter(_CJK.findall(text))
    counts.update(_CJK.sub(" ", text).split())
    return counts


def passage_word_counts(source: str, quoted: str) -> tuple[int, int]:
    """Count source Markdown words in the quote and in the full page or section.

    A passage may repeat a heading or table header for context. Each word can
    contribute only as many occurrences as the source contains.
    """
    if quoted == source:
        total = word_count(source)
        return total, total
    available = _word_occurrences(source)
    return (_word_occurrences(quoted) & available).total(), available.total()


def has_cjk(text: str) -> bool:
    """Whether word counts of this text count characters (see `content_units`)."""
    return _CJK.search(text) is not None


@dataclass(frozen=True, slots=True)
class ContentNode:
    tag: str
    text: str = ""
    children: tuple[ContentNode, ...] = ()
    attrs: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attrs", MappingProxyType(dict(self.attrs)))


@dataclass(frozen=True, slots=True)
class Block(ContentNode):
    """A semantic block with inline or nested block children."""


@dataclass(frozen=True, slots=True)
class Inline(ContentNode):
    """Text or an inline element."""


@dataclass(frozen=True, slots=True)
class ContentTree:
    root: ContentNode
    base_url: str
    diagrams: Mapping[str, str] = field(default_factory=dict)


def plain(node: ContentNode) -> str:
    return node.text + "".join(plain(c) for c in node.children)


def readable_text(node: ContentNode) -> str:
    """Count words with block/cell boundaries, preserving adjacent inline fragments."""
    text = node.text + "".join(readable_text(child) for child in node.children)
    return f" {text} " if isinstance(node, Block) or node.tag == "br" else text
