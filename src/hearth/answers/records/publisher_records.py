"""The publisher records an `evidence` call reads first: one registry of phrase helpers.

docs/DESIGN.md section 10, Publisher records named by the question.
Four real-task runs on 2026-11-26 (finance,
research material, fresh facts, health) showed one pattern: the publisher's own record
existed and read in a second or two, and `evidence` did not go to it. Each helper below
names a record only for a question that plainly asks for it, and nothing otherwise; the
first helper that names one answers. Finance (finance_records.py) comes first, unchanged.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from hearth.answers.records.civic import minimum_wage, register, scotus, uscis_fees
from hearth.answers.records.fda import labels, recalls, shortages
from hearth.answers.records.finance_records import finance_records
from hearth.answers.records.finance_records import record_title as finance_title
from hearth.answers.records.fresh import quakes, rates, weather
from hearth.answers.records.health import pubmed, trials
from hearth.answers.records.now import bls, fed, gas, mortgage, scores
from hearth.answers.records.papers import papers
from hearth.answers.records.publisher_record import Record
from hearth.answers.records.releases import releases
from hearth.answers.records.runtime import runtime
from hearth.changes.runtime_releases import SPECS

__all__ = ["HELPERS", "Record", "records", "style"]

Helper = Callable[[str, date], tuple[Record, ...]]
Style = Literal["whole", "focus", "forms"]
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
    ("bls", bls),
    ("fed", fed),
    ("mortgage", mortgage),
    ("scores", scores),
    ("gas", gas),
    ("register", register),
    ("scotus", scotus),
    ("minimum_wage", minimum_wage),
    ("uscis_fees", uscis_fees),
    # Before `releases`: "latest Python version" is the language's, not a repository's.
    ("runtime", runtime),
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
    ("https://api.github.com/search/", "GitHub's own ", "whole"),
    ("https://pypi.org/pypi/", "PyPI's own ", "whole"),
    ("https://registry.npmjs.org/", "npm's own ", "whole"),
    ("https://www.bls.gov/news.release/", "BLS's own ", "whole"),
    ("https://www.federalreserve.gov/monetarypolicy/", "Federal Reserve's own ", "whole"),
    ("https://www.freddiemac.com/pmms/", "Freddie Mac's own ", "whole"),
    ("https://site.api.espn.com/", "ESPN's own ", "whole"),
    ("https://gasprices.aaa.com/", "AAA's own ", "focus"),
    ("https://www.federalregister.gov/api/", "Federal Register's own ", "whole"),
    ("https://www.supremecourt.gov/opinions/", "Supreme Court's own ", "whole"),
    ("https://www.dol.gov/agencies/whd/", "Department of Labor's own ", "focus"),
    ("https://www.uscis.gov/sites/default/files/", "USCIS's own ", "forms"),
    ("https://api.weather.gov/points/", "NWS's own ", "focus"),
    ("https://earthquake.usgs.gov/", "USGS's own ", "whole"),
    ("https://data-api.ecb.europa.eu/", "ECB's own ", "whole"),
    *((spec.data, f"{spec.label}'s own ", "whole") for spec in SPECS.values()),
)


def records(question: str, today: date | None = None) -> tuple[Record, ...]:
    """The records that answer the question, best first; nothing when none does.

    At most three, except a finance week, which needs its five weekday calendars.
    """
    if found := _finance(question, today):
        return found
    # New York's day: at 01:52 UTC on November 27 "today's NFL games" were still
    # Thanksgiving's (fresh-facts W2 asked live, 2026-11-26 evening).
    day = today or datetime.now(ZoneInfo("America/New_York")).date()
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
