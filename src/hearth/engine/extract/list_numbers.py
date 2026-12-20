"""The numbers an ordered list shows, by the HTML standard's rules for `<ol>` and `<li value>`.

Markdown numbers a list from its first item and ignores the rest, so a countdown, a list that
skips with `<li value>` or a lettered outline would be renumbered by any renderer. A list that
Markdown would number the same way stays a Markdown list; any other keeps each label as text.
"""

import re
from collections.abc import Sequence
from itertools import pairwise

from hearth.engine.content import ContentNode

_INTEGER = re.compile(r"[ \t\n\f\r]*([+-]?)([0-9]+)")
_INT_MAX = 2**31 - 1
# A CommonMark list starts at nine digits or fewer, and never at a negative number.
_MARKDOWN_MAX = 999_999_999
_ROMAN = (
    (1000, "m"),
    (900, "cm"),
    (500, "d"),
    (400, "cd"),
    (100, "c"),
    (90, "xc"),
    (50, "l"),
    (40, "xl"),
    (10, "x"),
    (9, "ix"),
    (5, "v"),
    (4, "iv"),
    (1, "i"),
)


def html_integer(value: str | None) -> int | None:
    """HTML's "rules for parsing integers": leading space and sign, digits, trailing text ignored.

    Browsers keep the result in 32 bits; a number outside them is as good as none.
    """
    match = _INTEGER.match(value or "")
    digits = match[2].lstrip("0") if match else ""
    if match is None or len(digits) > 10:
        return None
    number = int(digits or "0") * (-1 if match[1] == "-" else 1)
    return number if -_INT_MAX - 1 <= number <= _INT_MAX else None


def ordinals(node: ContentNode, items: Sequence[ContentNode]) -> list[int]:
    """Each item's ordinal value: `start` (or the item count, counting down), then `value`s."""
    descending = "reversed" in node.attrs
    start = html_integer(node.attrs.get("start"))
    if start is None:
        start = len(items) if descending else 1
    step = -1 if descending else 1
    number = start - step
    values: list[int] = []
    for item in items:
        explicit = html_integer(item.attrs.get("value"))
        number = number + step if explicit is None else explicit
        values.append(number)
    return values


def _letters(number: int) -> str:
    text = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        text = chr(ord("a") + remainder) + text
    return text


def _numeral(number: int) -> str:
    text = ""
    for size, symbol in _ROMAN:
        count, number = divmod(number, size)
        text += symbol * count
    return text


def label(number: int, kind: str) -> str:
    """The marker the page shows for one ordinal, without its full stop.

    CSS gives letters and Roman numerals no symbol for zero or a negative number (and Roman
    numerals none past 3999), so those show in digits.
    """
    if kind in {"a", "A"} and number >= 1:
        text = _letters(number)
    elif kind in {"i", "I"} and 1 <= number <= 3999:
        text = _numeral(number)
    else:
        return str(number)
    return text.upper() if kind.isupper() else text


def is_markdown_numbering(numbers: Sequence[int], kind: str) -> bool:
    """Whether a Markdown renderer would number these items as the page does."""
    return (
        kind not in {"a", "A", "i", "I"}
        and numbers[0] >= 0
        and numbers[-1] <= _MARKDOWN_MAX
        and all(later == earlier + 1 for earlier, later in pairwise(numbers))
    )
