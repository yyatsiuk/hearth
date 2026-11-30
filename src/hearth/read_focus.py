"""The requested projection travels with one daemon call, outside the wire models."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

TABLE_RESULT_LIMIT = 2400


def table_url(url: str) -> bool:
    try:
        # A .zip is read as a table when it holds a workbook or a CSV (FAOSTAT's bulk files);
        # the UN publishes its WPP2024 CSV files gzipped.
        return (
            urlsplit(url)
            .path.lower()
            .endswith((".csv", ".tsv", ".xlsx", ".zip", ".csv.gz", ".tsv.gz", ".txt.gz"))
        )
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class Focus:
    query: str
    limit: int
    deadline: float | None = None


current_focus: ContextVar[Focus | None] = ContextVar("hearth_read_focus", default=None)
# Meta of a PDF read for a query: every page the time allowed, not one window (pdf.py). The
# cache keeps it apart from the window an ordinary read stores (cache.py).
PDF_SEARCH = "pdf_search"
# A whole read whose reply is shown, not saved: a data file over the inline cap then answers
# with its columns and first rows instead of a size error (the scrape tool sets it).
table_preview: ContextVar[bool] = ContextVar("hearth_table_preview", default=False)


@contextmanager
def previewing(enabled: bool) -> Iterator[None]:
    token = table_preview.set(enabled)
    try:
        yield
    finally:
        table_preview.reset(token)


@contextmanager
def focused(query: str | None, limit: int, *, deadline: float | None = None) -> Iterator[None]:
    token = current_focus.set(
        Focus(query.strip(), limit, deadline) if query and query.strip() else None
    )
    try:
        yield
    finally:
        current_focus.reset(token)
