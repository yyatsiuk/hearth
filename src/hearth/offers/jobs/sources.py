"""The sources a job call asks, the address each is asked at, and when it is asked.

Read with the public reader on 2026-11-26 (paid fallback off): Indeed, SimplyHired and Built
In search pages carry their cards as page data or card Markdown; the USAJOBS search page and
its announcement API carry federal postings; Remote OK's API remote ones; Greenhouse, Lever and
Ashby feeds an employer's own board. ZipRecruiter answered one search and refused the next with
a Cloudflare challenge (HTTP 403), so it is not asked. linkedin.com is never asked.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal
from urllib.parse import quote_plus, urlencode

from hearth.offers.homes.places import STATES
from hearth.offers.jobs.contracts import JobQuery
from hearth.offers.jobs.pages import Found, Page
from hearth.offers.jobs.series import query_series
from hearth.offers.jobs.sites import boards, builtin, indeed, smartrecruiters, usajobs
from hearth.offers.jobs.text import query_words, slug

Group = Literal["board", "federal", "aggregator", "remote"]
_SERIES = re.compile(r"^\d{4}$")
# Remote OK files postings under single-word tags; a role noun maps to its tag.
_TAGS = {"designer": "design", "developer": "dev", "engineer": "dev", "writer": "writing"}
_SENIORITY = frozenset(("senior", "staff", "lead", "principal", "junior", "head", "chief"))
# Descriptions and departments for every posting: a board of several hundred postings was
# about 9.6 MB in 3.4 s (2026-11-26) and priced every matching row; a board over 24 MB is
# read without.
GREENHOUSE_CONTENT = "?content=true"


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    group: Group
    parse: Callable[[Page, JobQuery], Found]
    # The first page's address for a query, or None when this query does not ask the source.
    address: Callable[[JobQuery, date], str | None]


def _what(q: JobQuery) -> str:
    return f"{q.query} {q.employer}" if q.employer else q.query


def _where(q: JobQuery) -> str:
    place = q.place
    if place is None:
        return ""
    if place.remote and not place.city:
        return "Remote"
    return f"{place.city}, {place.state}" if place.city else STATES[str(place.state)]


def series(q: JobQuery) -> tuple[str, ...]:
    """Features, or a query word, that name a federal occupational series, such as 2210."""
    codes = tuple(f for f in q.features if _SERIES.fullmatch(f))
    typed = query_series(q)
    return (*codes, typed) if typed and typed not in codes else codes


def _indeed(q: JobQuery, today: date) -> str:
    radius = f"&radius={q.radius_mi}" if q.radius_mi else ""
    return f"https://www.indeed.com/jobs?{urlencode({'q': _what(q), 'l': _where(q)})}{radius}"


def _simplyhired(q: JobQuery, today: date) -> str:
    return f"https://www.simplyhired.com/search?{urlencode({'q': _what(q), 'l': _where(q)})}"


def _builtin(q: JobQuery, today: date) -> str:
    search = urlencode({"search": _what(q)})
    place = q.place
    if place is not None and place.remote and not place.city:
        return f"https://builtin.com/jobs/remote?{search}"
    if place is None:
        return f"https://builtin.com/jobs?{search}"
    where = {"state": STATES[str(place.state)], "country": "USA"}
    if place.city:
        where = {"city": place.city, **where}
    return f"https://builtin.com/jobs?{search}&{urlencode(where)}"


def _usajobs(q: JobQuery, today: date) -> str | None:
    if q.employer:
        return None
    remote_only = q.place is None or (q.place.remote and not q.place.city)
    where = "" if remote_only else f"&l={quote_plus(_where(q))}"
    return f"https://www.usajobs.gov/search/results/?k={quote_plus(q.query)}{where}"


def _announcements(q: JobQuery, today: date) -> str | None:
    codes = series(q)
    if not codes or q.employer:
        return None
    # Announcements that close today or later; their own status says which ended early.
    query = urlencode({"PositionSeries": codes[0], "StartPositionCloseDate": f"{today:%m-%d-%Y}"})
    return f"https://data.usajobs.gov/api/historicjoa?{query}"


def remote_tag(q: JobQuery) -> str:
    named = [w for w in query_words(q.query) if w not in _SENIORITY]
    # "backend engineer" files under backend; "product designer" under design.
    if len(named) >= 2 and named[-1] in {"engineer", "developer"} and named[0] != "software":
        return named[0]
    return next((_TAGS[w] for w in named if w in _TAGS), named[-1] if named else "dev")


def _remoteok(q: JobQuery, today: date) -> str | None:
    if q.place is None or not q.place.remote or q.employer:
        return None
    return f"https://remoteok.com/api?tag={quote_plus(remote_tag(q))}"


def _greenhouse(q: JobQuery, today: date) -> str | None:
    return (
        f"https://boards-api.greenhouse.io/v1/boards/{slug(q.employer)}/jobs{GREENHOUSE_CONTENT}"
        if q.employer
        else None
    )


def _ashby(q: JobQuery, today: date) -> str | None:
    if not q.employer:
        return None
    return (
        f"https://api.ashbyhq.com/posting-api/job-board/{slug(q.employer)}?includeCompensation=true"
    )


def _lever(q: JobQuery, today: date) -> str | None:
    if not q.employer:
        return None
    return (
        f"https://api.lever.co/v0/postings/{slug(q.employer)}?mode=json&limit={boards.LEVER_PAGE}"
    )


def _smartrecruiters(q: JobQuery, today: date) -> str | None:
    if not q.employer:
        return None
    page = smartrecruiters.PAGE
    return f"https://api.smartrecruiters.com/v1/companies/{slug(q.employer)}/postings?limit={page}"


SOURCES: dict[str, Source] = {
    s.key: s
    for s in (
        Source("greenhouse", "Greenhouse board", "board", boards.greenhouse, _greenhouse),
        Source("ashby", "Ashby board", "board", boards.ashby, _ashby),
        Source("lever", "Lever board", "board", boards.lever, _lever),
        Source(
            "smartrecruiters",
            "SmartRecruiters board",
            "board",
            smartrecruiters.postings,
            _smartrecruiters,
        ),
        Source(
            "usajobs_api", "USAJOBS announcements", "federal", usajobs.announcements, _announcements
        ),
        Source("usajobs", "USAJOBS", "federal", usajobs.search, _usajobs),
        Source("remoteok", "Remote OK", "remote", boards.remoteok, _remoteok),
        Source("indeed", "Indeed", "aggregator", indeed.indeed, _indeed),
        Source("simplyhired", "SimplyHired", "aggregator", indeed.simplyhired, _simplyhired),
        Source("builtin", "Built In", "aggregator", builtin.builtin, _builtin),
    )
}
# An employer's board is looked for on each host in turn; the first that has one is read.
BOARD_ORDER = ("greenhouse", "ashby", "lever", "smartrecruiters")
ORDER = {key: index for index, key in enumerate(SOURCES)}
