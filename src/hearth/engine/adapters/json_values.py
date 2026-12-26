"""Reads of public JSON that may not have the documented shape: a wrong type reads as empty."""

from __future__ import annotations


def mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def items(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def records(value: object) -> list[dict[str, object]]:
    return [item for item in items(value) if isinstance(item, dict)]


def text(value: object) -> str:
    """A scalar as text; lists, objects, booleans and nothing are empty."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return str(value).strip()
