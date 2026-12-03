"""Recognize visible, unfilled values in either a plain or a rendered HTML reading."""

import re
from collections import deque

from hearth.output.sections import fence_after_line

# A script can leave a value slot unfilled even when the surrounding prose is substantial.
_MARKER = re.compile(r"Invalid date|NaN|undefined|\{\{|\$\{")
_SLOT = r"(?:\b(?:NaN|undefined)\b|\{\{\s*(?:[\w.]+\s*)?\}\}|\$\{\s*\})"
_NUMERIC_LABEL = r"(?i:\b(?:price|rate|balance|amount|total|count|quantity|value|APY|APR)\b)"
_UNFILLED = re.compile(
    rf"[$£€¥]\s*{_SLOT}|{_SLOT}\s*(?:%|(?i:\b(?:APY|APR|USD|EUR|GBP)\b))"
    rf"|{_NUMERIC_LABEL}\s*:\s*{_SLOT}"
    r"|\{\{\s*\}\}|\$\{\s*\}"
)
_CODE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_DATE = re.compile(
    r"(?:\d{1,4}[-./]\d{1,2}[-./]\d{1,4}|(?:\d{1,2} [^\W\d_]{3,9}|[^\W\d_]{3,9} \d{1,2},?) \d{4})"
)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def _unfilled_fields(lines: deque[str]) -> bool:
    """A printed label and value, or two adjoining date-range fields (M10)."""
    if (
        len(lines) >= 2
        and re.fullmatch(_SLOT, lines[-1])
        and re.fullmatch(_NUMERIC_LABEL, lines[-2].strip(":* "))
    ):
        return True
    if len(lines) != 4:
        return False
    first, start, second, end = lines
    if {first.casefold().strip(":* "), second.casefold().strip(":* ")} != {"from", "to"}:
        return False
    values = (start, end)
    return "Invalid date" in values and all(
        v == "Invalid date" or _DATE.fullmatch(v) for v in values
    )


def unfilled_value(markdown: str) -> bool:
    if not _MARKER.search(markdown):
        return False
    fence = None
    columns: list[str] = []
    fields: deque[str] = deque(maxlen=4)
    for line in markdown.splitlines():
        previous = fence
        fence = fence_after_line(fence, line)
        if previous is not None or fence is not None:
            fields.clear()
            continue
        if value := line.strip():
            fields.append(value)
            if _unfilled_fields(fields):
                return True
        row = line.startswith("|")
        if not row:
            columns = []
        if row and not columns:
            columns = re.split(r"(?<!\\)\|", line.strip("|"))
        if not _MARKER.search(line):
            continue
        # Link targets and code examples can contain placeholders without displaying a value.
        shown = _LINK.sub(r"\1", _CODE.sub(" ", line)).replace("*", "")
        # A standalone undefined paragraph can be all a scripted field has produced.
        if shown.strip() == "undefined" or _UNFILLED.search(shown):
            return True
        if row:
            cells = re.split(r"(?<!\\)\|", shown.strip("|"))
            # A rate column or a numeric row label supplies context; a glossary can define NaN.
            for header, cell in zip(columns, cells, strict=False):
                if re.fullmatch(_SLOT, cell.strip()) and (
                    re.search(_NUMERIC_LABEL, header)
                    or re.search(_NUMERIC_LABEL, cells[0])
                    or re.search(r"\b\d+\b", cells[0])
                ):
                    return True
    return False
