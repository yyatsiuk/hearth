"""The requested projection travels with one daemon call, outside the wire models."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

TABLE_RESULT_LIMIT = 2400


def table_url(url: str) -> bool:
    try:
        return urlsplit(url).path.lower().endswith((".csv", ".xlsx"))
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class Focus:
    query: str
    limit: int
    deadline: float | None = None


current_focus: ContextVar[Focus | None] = ContextVar("hearth_read_focus", default=None)


@contextmanager
def focused(query: str | None, limit: int, *, deadline: float | None = None) -> Iterator[None]:
    token = current_focus.set(
        Focus(query.strip(), limit, deadline) if query and query.strip() else None
    )
    try:
        yield
    finally:
        current_focus.reset(token)
