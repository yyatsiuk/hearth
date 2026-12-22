"""The requested projection travels with one daemon call, outside the wire models."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

TABLE_RESULT_LIMIT = 2400
# A scrape's row query may fill the max_chars its caller sets, up to this: 77 narrow rows
# of a county fit 20,000 characters, and twelve were shown (Caltrans truck counts,
# 2026-11-30). Without one it keeps TABLE_RESULT_LIMIT.
TABLE_SCRAPE_LIMIT = 100_000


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
    start: int = 0  # matched rows to skip: the caller's offset with a row query
    rows: int | None = None  # a row reply's size when the caller set max_chars


@dataclass(frozen=True, slots=True)
class Export:
    """A save of a data file: every row, or every row the query matches."""

    query: str
    format: str  # "csv" for a .csv path, else "text" (a Markdown table per sheet)


table_export: ContextVar[Export | None] = ContextVar("hearth_table_export", default=None)


@contextmanager
def exporting(export: Export | None) -> Iterator[None]:
    token = table_export.set(export)
    try:
        yield
    finally:
        table_export.reset(token)


current_focus: ContextVar[Focus | None] = ContextVar("hearth_read_focus", default=None)
# Meta of a PDF read for a query: every page the time allowed, not one window (pdf.py). The
# cache keeps it apart from the window an ordinary read stores (cache.py).
PDF_SEARCH = "pdf_search"
# Warning of a PDF parsed only until its reply was full (engine/pdf/reader.py). The cache
# keeps it from a read that shows more (cache/store.py).
PDF_REPLY_FULL = "pdf_reply_full"
# Characters of the document a scrape's reply shows (offset + max_chars), so a long PDF can
# stop there; None for every caller that takes the document whole.
reply_chars: ContextVar[int | None] = ContextVar("hearth_reply_chars", default=None)
# A whole read whose reply is shown, not saved: a data file over the inline cap then answers
# with its columns and first rows instead of a size error (the scrape tool sets it).
table_preview: ContextVar[bool] = ContextVar("hearth_table_preview", default=False)


# A named evidence read uses the PDF query window even for a URL with no .pdf
# suffix. Other content types retain their own query handling.
named_pdf_query: ContextVar[bool] = ContextVar("hearth_named_pdf_query", default=False)


def searching_pdf() -> bool:
    return named_pdf_query.get() or current_focus.get() is not None


@contextmanager
def showing(chars: int | None) -> Iterator[None]:
    token = reply_chars.set(chars)
    try:
        yield
    finally:
        reply_chars.reset(token)


@contextmanager
def previewing(enabled: bool) -> Iterator[None]:
    token = table_preview.set(enabled)
    try:
        yield
    finally:
        table_preview.reset(token)


@contextmanager
def focused(
    query: str | None,
    limit: int,
    *,
    deadline: float | None = None,
    start: int = 0,
    rows: int | None = None,
) -> Iterator[None]:
    token = current_focus.set(
        Focus(query.strip(), limit, deadline, start, rows) if query and query.strip() else None
    )
    try:
        yield
    finally:
        current_focus.reset(token)
