"""Semantic content values shared by the distiller and Markdown emitter."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from hearth.reply_memo import per_reply

# Han, Kana and Hangul need character units: whitespace alone marks whole articles thin.
CJK_RANGES = (
    "\u1100-\u11ff\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff"
    "\u3131-\u318e\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff"
    "\uf900-\ufaff\uff66-\uff9d\U0001b000-\U0001b16f"
    "\U00020000-\U0002fa1f\U00030000-\U000323af"
)
_CJK = re.compile(f"[{CJK_RANGES}]")
# One match for each whitespace-separated token that holds a letter or a digit: `[^\W_]` is
# what `str.isalnum` accepts, and the rest of the token goes with its first such character.
_WORD_TOKEN = re.compile(r"[^\W_]\S*")


HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*0)\s*(?:!important\s*)?(?:;|$)",
    re.I,
)


def content_units(text: str) -> int:
    """Count CJK characters individually, plus ordinary whitespace-separated words."""
    # ASCII text holds no CJK character, and asking that costs nothing.
    if text.isascii():
        return len(_WORD_TOKEN.findall(text))
    remainder, characters = _CJK.subn(" ", text)
    return characters + len(_WORD_TOKEN.findall(remainder))


# The PDF reader marks each page, and each table row it moved to the page before, in a comment.
_COMMENT = re.compile(r"<!--[^\n]*?-->")


def word_count(text: str) -> int:
    """Words as passages count them in source Markdown: the units `content_units` counts.

    Table pipes, rules, bullets and the PDF reader's page comments are no words. The skipped-word
    markers of a passage reply count the same units as the page's word total, so they add up.
    """
    return content_units(_COMMENT.sub(" ", text) if "<!--" in text else text)


@per_reply
def token_count(text: str) -> int:
    """Whitespace-separated tokens, each CJK character one: the size of a short label or row.

    Table pipes and rules count here, as the layout thresholds that use it were set with them.
    Block positions and skip markers use `word_count`.
    """
    if text.isascii():
        return len(text.split())
    remainder, characters = _CJK.subn(" ", text)
    return characters + len(remainder.split()) if characters else len(text.split())


def has_cjk(text: str) -> bool:
    """Whether word counts of this text count characters (see `content_units`)."""
    return not text.isascii() and _CJK.search(text) is not None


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
