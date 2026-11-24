"""The requested projection travels with one daemon call, outside the wire models."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Focus:
    query: str
    limit: int


current_focus: ContextVar[Focus | None] = ContextVar("hearth_read_focus", default=None)


@contextmanager
def focused(query: str | None, limit: int) -> Iterator[None]:
    token = current_focus.set(Focus(query.strip(), limit) if query and query.strip() else None)
    try:
        yield
    finally:
        current_focus.reset(token)
