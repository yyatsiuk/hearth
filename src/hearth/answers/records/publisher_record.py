"""A publisher's own record that answers a question: its address and how a reply lists it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Record:
    """`follow`, when set, names a second record from this one's reading (the works citing a
    paper need the paper's OpenAlex id, which only the paper's own record gives)."""

    url: str
    title: str
    follow: Callable[[str], Record | None] | None = None
