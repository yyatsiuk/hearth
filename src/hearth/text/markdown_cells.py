"""Cells in a Markdown table row, preserving escaped pipes."""

import re

_PIPE = re.compile(r"(?<!\\)\|")


def cells(row: str) -> tuple[str, ...]:
    text = row.strip().removeprefix("|").removesuffix("|")
    return tuple(c.strip() for c in _PIPE.split(text))
