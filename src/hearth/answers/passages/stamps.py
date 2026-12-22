"""A value and the line that dates it are one passage, with a short label above the value.

The line that says when a value was true ("Price as of 11/26/26", "Mid-market rate at
21:16 UTC") and the value itself rarely share a word with the question, and each was
chosen without the other: AAA's California page kept its label and its "Price as of"
line and skipped the price between them; Xe's kept the time and skipped the rate
(2026-11-26).
"""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, is_list_item
from hearth.reply_memo import per_reply_by_identity

_DATE = re.compile(
    r"\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}\b|"
    r"\b\d{1,2}\s*(?:am|pm|a\.m\.|p\.m\.)|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2}\b",
    re.I,
)
_STAMP_WORDS = re.compile(r"\b(?:as of|updated|last updated|rate at|valid (?:as of|on))\b", re.I)
_DIGIT = re.compile(r"\d")
_LETTER = re.compile(r"[^\W\d_]")
_STAMP_CHARS = 80
_VALUE_CHARS = 100
_BARE_VALUE_CHARS = 24
_LABEL_CHARS = 60


def _short(block: Block, limit: int) -> str:
    text = block.text.strip()
    if block.kind != "prose" or is_list_item(text) or len(text) > limit or text.count("\n") > 1:
        return ""
    return text


def _stamp(block: Block) -> bool:
    text = _short(block, _STAMP_CHARS)
    if not text or not _DATE.search(text):
        return False
    # "Price as of 11/26/26", or a line that is only a date and time ("2 PM MST Nov 26").
    return bool(_STAMP_WORDS.search(text)) or len(_LETTER.findall(_DATE.sub("", text))) <= 6


def stamped_values(page: Sequence[Block]) -> dict[int, tuple[int, ...]]:
    """The result is shared between callers: do not change it."""
    return _stamped_values(tuple(page))


@per_reply_by_identity
def _stamped_values(page: tuple[Block, ...]) -> dict[int, tuple[int, ...]]:
    """Units of [label,] value, stamp: keyed by their first block."""
    units: dict[int, tuple[int, ...]] = {}
    for j in range(1, len(page)):
        value = _short(page[j - 1], _VALUE_CHARS)
        if not (
            _stamp(page[j])
            and value
            and _DIGIT.search(value)
            and not _stamp(page[j - 1])
            and page[j - 1].path == page[j].path
        ):
            continue
        start = j - 1
        label = _short(page[j - 2], _LABEL_CHARS) if j >= 2 else ""
        if (
            label
            and len(value) <= _BARE_VALUE_CHARS
            and page[j - 2].path == page[j].path
            and _LETTER.search(label)
            and not _DIGIT.search(label)
        ):
            start = j - 2
        units[start] = tuple(range(start, j + 1))
    return units
