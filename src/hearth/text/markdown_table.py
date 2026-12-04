"""Render values and rows as GitHub Markdown table cells."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time


def _cell(value: object) -> str:
    if isinstance(value, datetime) and value.time() == time():
        value = value.date()  # spreadsheets store dates as midnight timestamps
    text = "" if value is None else str(value)
    return " ".join(text.split()).replace("|", "\\|")


def cell(value: object) -> str:
    """One cell's text as a table shows it: dates without midnight, whitespace collapsed."""
    return _cell(value)


def table(rows: Sequence[Sequence[object]]) -> str:
    """A GitHub table; the first row is the header."""
    width = max((len(row) for row in rows), default=0)
    if not width:
        return ""
    padded = [[_cell(value) for value in row] + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(padded[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in padded[1:]]
    return "\n".join(lines)
