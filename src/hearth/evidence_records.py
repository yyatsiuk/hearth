"""The publisher records an evidence call named from the question, shown whole when small.

docs/DESIGN.md section 10, Evidence for a question. `daemon/evidence_answer.py` lists the
records `finance_records` names first, as primary sources. Cut to passages like any page,
the Nasdaq quote record showed its last sale and lost the market cap two lines below it, and
the SEC insider report showed its header and none of its transactions (2026-11-26). Such a
record is shown whole up to `RECORD_CHARS`; a longer one keeps its first lines (a table's
header and first rows, newest first as the adapter writes them) and says how many rows it
left out. The rest of the reply's room goes to the other sources as before.
"""

from __future__ import annotations

import re

from hearth.evidence_official import PRIMARY_MARK
from hearth.finance_records import record_title
from hearth.models import SearchResult

# About what the quote record (0.8 KB) needs whole, and an insider report's first rows.
RECORD_CHARS = 2500
_ADDRESSES = ("https://www.nasdaq.com/market-activity/", "https://www.sec.gov/cgi-bin/own-disp?")
_SEPARATOR = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+\s*$")
_NOTE = "[… {} more rows of this record left out …]"
_REST = "[… the rest of this record left out …]"


def named_record(result: SearchResult) -> bool:
    """Whether a listing is a record the call named from the question, not any primary source."""
    return result.url.startswith(_ADDRESSES) and result.title == PRIMARY_MARK + record_title(
        result.url
    )


def record_excerpt(text: str, size: int) -> str:
    """The record whole when it fits `size`; otherwise its first lines up to `size` and how
    many table rows were left out. A table header is never kept without a row below it."""
    if len(text) <= size:
        return text
    lines = text.splitlines()
    room = size - len(_NOTE.format(len(lines))) - 2
    kept: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > room:
            break
        kept.append(line)
        used += len(line) + 1
    while len(kept) >= 2 and _SEPARATOR.match(kept[-1]):
        del kept[-2:]  # a header and its separator with no row under them
    left = lines[len(kept) :]
    rows = sum(
        line.startswith("|")
        and not _SEPARATOR.match(line)
        and not (n + 1 < len(left) and _SEPARATOR.match(left[n + 1]))
        for n, line in enumerate(left)
    )
    note = _NOTE.format(rows) if rows else _REST
    return "\n".join(kept).rstrip() + "\n\n" + note
