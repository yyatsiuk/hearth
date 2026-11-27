"""The publisher records an `evidence` call reads first: one registry of phrase helpers.

docs/DESIGN.md section 10, Publisher records. Four real-task runs on 2026-11-26 (finance,
research material, fresh facts, health) showed one pattern: the publisher's own record
existed and read in a second or two, and `evidence` did not go to it. Each helper below
names a record only for a question that plainly asks for it, and nothing otherwise; the
first helper that names one answers. Finance (finance_records.py) comes first, unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Literal

from hearth.finance_records import finance_records
from hearth.finance_records import record_title as finance_title
from hearth.publisher_record import Record
from hearth.records_fda import labels, recalls, shortages
from hearth.records_fresh import quakes, rates, weather
from hearth.records_health import pubmed, trials
from hearth.records_papers import papers
from hearth.records_releases import releases

__all__ = ["HELPERS", "Record", "records", "style"]

Helper = Callable[[str, date], tuple[Record, ...]]
Style = Literal["whole", "focus"]
# At most three records a call, so that web results keep most of `pages`.
MOST = 3


def _finance(question: str, today: date | None) -> tuple[Record, ...]:
    # Without a fixed day, finance keeps its own (New York's).
    return tuple(Record(url, finance_title(url)) for url in finance_records(question, today=today))


HELPERS: tuple[tuple[str, Helper], ...] = (
    ("finance", _finance),
    ("papers", papers),
    ("trials", trials),
    ("pubmed", pubmed),
    ("labels", labels),
    ("shortages", shortages),
    ("recalls", recalls),
    ("weather", weather),
    ("quakes", quakes),
    ("rates", rates),
    ("releases", releases),
)
_FINANCE = ("https://www.nasdaq.com/market-activity/", "https://www.sec.gov/cgi-bin/own-disp?")
# How a reply shows each record: whole (or its first lines, newest or highest first), or
# its opening lines and the paragraphs the question names (a label of 30,000 characters,
# a forecast of fourteen periods). Address, title opening, style.
_STYLES: tuple[tuple[str, str, Style], ...] = (
    ("https://api.openalex.org/", "OpenAlex's own ", "whole"),
    ("https://doi.org/", "OpenAlex's own ", "whole"),
    ("https://api.crossref.org/", "Crossref's own ", "whole"),
    ("https://clinicaltrials.gov/", "ClinicalTrials.gov's own ", "whole"),
    ("https://api.fda.gov/drug/label.json", "openFDA's own ", "focus"),
    ("https://api.fda.gov/drug/enforcement.json", "openFDA's own ", "whole"),
    ("https://api.fda.gov/drug/shortages.json", "openFDA's own ", "whole"),
    ("https://eutils.ncbi.nlm.nih.gov/", "PubMed's own ", "whole"),
    ("https://api.github.com/repos/", "GitHub's own ", "whole"),
    ("https://pypi.org/pypi/", "PyPI's own ", "whole"),
    ("https://registry.npmjs.org/", "npm's own ", "whole"),
    ("https://api.weather.gov/points/", "NWS's own ", "focus"),
    ("https://earthquake.usgs.gov/", "USGS's own ", "whole"),
    ("https://data-api.ecb.europa.eu/", "ECB's own ", "whole"),
)


def records(question: str, today: date | None = None) -> tuple[Record, ...]:
    """The records that answer the question, best first; nothing when none does.

    At most three, except a finance week, which needs its five weekday calendars.
    """
    if found := _finance(question, today):
        return found
    day = today or datetime.now(UTC).date()
    for _, helper in HELPERS[1:]:
        if found := helper(question, day):
            return found[:MOST]
    return ()


def style(url: str, title: str) -> Style | None:
    """How a reply shows a listing the call added from the question; None for any other."""
    if url.startswith(_FINANCE):
        return "whole" if title == finance_title(url) else None
    return next(
        (
            shown
            for address, opening, shown in _STYLES
            if url.startswith(address) and title.startswith(opening)
        ),
        None,
    )
