"""Federal postings: the USAJOBS search page and USAJOBS's public announcement API.

The search page (measured 2026-11-26) lists 25 cards a page with "1 - 25 of 170" (an en dash) above
them: title, agency, place, "Open 11/25/2026 to 12/09/2026" and "Starting at $89,508 Per year
(GS 13)", the low end of the pay only. The announcement API
(`data.usajobs.gov/api/historicjoa`, no key) answers by occupational series with the full
pay range, grades, open and close dates and the announcement's status; it held postings
opened the day before. An announcement that ended early carries a status such as "Job
closed" or "Candidate selected" (each one with an expire date in the 2026-11-26 sample), so
those are dropped as closed. Both name a posting by its control number, which joins them.
"""

import re
from typing import Any

from hearth.offers.jobs.contracts import JobQuery, Period, Posting
from hearth.offers.jobs.pages import Found, Page, from_iso, from_us, json_body, ref
from hearth.offers.jobs.pay import amount, numbers, parse_pay
from hearth.offers.jobs.places import is_remote

_CARD = re.compile(
    r"^## \[(?P<title>.+?)\]\((?P<url>https://www\.usajobs\.gov/job/(?P<id>\d+))\)", re.M
)
_OPEN = re.compile(r"Open (\d{2}/\d{2}/\d{4}) to (\d{2}/\d{2}/\d{4})")
_STARTING = re.compile(r"(Starting at \$[\d,]+(?:\.\d+)? Per (?:year|hour))(?: \(([^)]+)\))?", re.I)
_AGENCY = re.compile(r"^\*\*(?P<agency>.+?)\*\*\s*•?\s*(?P<department>.*)$")
_OF = re.compile(r"\d[\d,]*\s*[\u2013-]\s*\d[\d,]*\s+of\s+(\d[\d,]*)")
_OPEN_STATUS = frozenset(("Accepting applications", None))
_PERIODS: dict[str, Period] = {"Per Year": "year", "Per Hour": "hour"}
_PAGE_SIZE = 25


def _card(page: Page, match: re.Match[str], block: str) -> Posting:
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    agency = next((m for line in lines if (m := _AGENCY.match(line))), None)
    after = lines.index(agency[0]) + 1 if agency else 0
    place = lines[after] if after < len(lines) and not _OPEN.search(lines[after]) else None
    opened = next((m for line in lines if (m := _OPEN.search(line))), None)
    starting = next((m for line in lines if (m := _STARTING.search(line))), None)
    ident = match["id"]
    return Posting(
        source="usajobs",
        title=match["title"],
        employer=agency["agency"].strip() if agency else None,
        url=match["url"],
        ref=ref(page, f"USAJOBS card {ident}"),
        place=place,
        remote=is_remote(place),
        pay=parse_pay(starting[1]) if starting else None,
        posted=from_us(opened[1]) if opened else None,
        closes=from_us(opened[2]) if opened else None,
        grade=starting[2] if starting and starting[2] else None,
        text=" ".join(lines[: after + 4]),
        ident=f"usajobs:{ident}",
    )


def search(page: Page, q: JobQuery) -> Found:
    markdown = page.doc.markdown
    cards = list(_CARD.finditer(markdown))
    rows = tuple(
        _card(page, m, markdown[m.end() : cards[i + 1].start() if i + 1 < len(cards) else None])
        for i, m in enumerate(cards)
    )
    total = int(m[1].replace(",", "")) if (m := _OF.search(markdown)) else None
    number = int(m[1]) if (m := re.search(r"[?&]p=(\d+)", page.target.url)) else 1
    next_url = None
    if total and total > number * _PAGE_SIZE and len(rows) >= _PAGE_SIZE:
        next_url = re.sub(r"&p=\d+", "", page.target.url) + f"&p={number + 1}"
    return Found(rows, total, next_url)


def _grade(item: dict[str, Any]) -> str | None:
    scale, low, high = item.get("payScale"), item.get("minimumGrade"), item.get("maximumGrade")
    if not scale or not low:
        return None
    return f"{scale} {low}" if not high or high == low else f"{scale} {low}-{high}"


def _place(item: dict[str, Any]) -> str | None:
    named = [
        f"{loc.get('positionLocationCity')}, {loc.get('positionLocationState')}"
        for loc in item.get("positionlocations") or ()
        if isinstance(loc, dict) and loc.get("positionLocationCity")
    ]
    if not named:
        return None
    more = f" + {len(named) - 3} more" if len(named) > 3 else ""
    return "; ".join(named[:3]) + more


def _api_pay(item: dict[str, Any]) -> Any:
    period = _PERIODS.get(str(item.get("salaryType")))
    low, high = item.get("minimumSalary"), item.get("maximumSalary")
    if period is None or not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return None
    text = f"${low:,.0f} - ${high:,.0f} {str(item.get('salaryType')).lower()}"
    return numbers(amount(low), amount(high), period, text)


def _api_row(page: Page, item: dict[str, Any]) -> Posting | None:
    number, title = item.get("usajobsControlNumber"), item.get("positionTitle")
    if not isinstance(number, int) or not isinstance(title, str):
        return None
    status = item.get("positionOpeningStatus")
    series = " ".join(
        f"series {c.get('series')}" for c in item.get("jobcategories") or () if isinstance(c, dict)
    )
    grade = _grade(item)
    place = _place(item)
    return Posting(
        source="usajobs_api",
        title=title,
        employer=item.get("hiringAgencyName"),
        url=f"https://www.usajobs.gov/job/{number}",
        ref=ref(page, f"announcement {number}"),
        place=place,
        remote=is_remote(place),
        pay=_api_pay(item),
        posted=from_iso(item.get("positionOpenDate")),
        closes=from_iso(item.get("positionCloseDate")),
        own=True,
        closed=None if status in _OPEN_STATUS else f"USAJOBS says {str(status).casefold()}",
        grade=grade,
        text=f"{series} {grade or ''} {item.get('hiringDepartmentName') or ''}",
        ident=f"usajobs:{number}",
    )


def announcements(page: Page, q: JobQuery) -> Found:
    body = json_body(page)
    items = body.get("data") if isinstance(body, dict) else None
    rows = tuple(r for i in items or () if isinstance(i, dict) and (r := _api_row(page, i)))
    return Found(rows, len(items or ()))
