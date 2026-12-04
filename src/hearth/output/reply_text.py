"""Text helpers every reply renderer shares."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from hearth.engine.adapters.official_view import RecordView


def _line(value: str) -> str:
    return " ".join(value.split())


def _bounded(value: str, limit: int = 1200) -> str:
    suffix = "… (truncated)"
    if len(value) <= limit:
        return value
    return value[: limit - len(suffix)].rstrip() + suffix


def _delimiters(label: str, token: str | None = None) -> tuple[str, str]:
    token = token or secrets.token_hex(16)
    return (
        f"--- {label} (untrusted; token={token}) ---",
        f"--- end of {label} (token={token}) ---",
    )


def _record_content(content: str, record: RecordView | None) -> list[str]:
    if record is None:
        return [content]
    opening, closing = _delimiters("page content")
    return [opening, content, closing]
