"""Employers' own boards (Greenhouse, Lever, Ashby) and Remote OK: JSON feeds.

These are the public posting feeds employers embed in their career pages. Measured
2026-11-26 through the public reader: Greenhouse's `/jobs` list answered with every posting
of a 634-posting board and `meta.total`, but no pay (`?content=true` adds the descriptions
and passed the reader's 5 MB cap on that board). Lever's feed for a large board also passed
the cap; `limit=100` pages answered (about 19 KB a posting). Ashby's board feed for a large
board passed the cap too and has no paging, so a large Ashby board cannot be read. Remote OK's
API (`/api?tag=`) lists recent remote postings with yearly pay numbers (0 when not stated);
its terms ask to link back and name it, which every row does.
"""

import html
import re
from typing import Any
from urllib.parse import urlsplit

from hearth.jobs.contracts import JobQuery, Pay, Period, Posting
from hearth.jobs.levels import asked_kinds, experience_years, has_kind
from hearth.jobs.pages import Found, Page, from_iso, from_millis, json_body, plain, ref
from hearth.jobs.pay import amount, numbers, parse_pay, range_text
from hearth.jobs.places import cities, is_remote
from hearth.jobs.ranges import for_place
from hearth.jobs.series import matching_query
from hearth.jobs.text import shows

LEVER_PAGE = 100
_LEVER_PERIODS: dict[str, Period] = {
    "per-year-salary": "year",
    "per-month-salary": "month",
    "per-hour-wage": "hour",
}
_ASHBY_PERIODS: dict[str, Period] = {"1 YEAR": "year", "1 MONTH": "month", "1 HOUR": "hour"}


def _whole(text: str, q: JobQuery) -> dict[str, Any]:
    """What a whole description shows: the asked features and kind words, the experience asked."""
    if not text:
        return {}
    wanted = (*matching_query(q).features, *asked_kinds(q.query))
    found = tuple(f for f in wanted if shows(f, [text]) or has_kind(f, [text]))
    return {"described": True, "found": found, "experience": experience_years(text)}


def _described(text: str, place: str | None, q: JobQuery) -> Pay | None:
    """The pay a description states for the posting's place (jobs/ranges.py)."""
    return for_place(text, cities(place), q.place) if text else None


def _greenhouse_row(page: Page, item: dict[str, Any], q: JobQuery) -> Posting | None:
    title, url = item.get("title"), item.get("absolute_url")
    if not isinstance(title, str) or not isinstance(url, str):
        return None
    place = (item.get("location") or {}).get("name")
    kinds = " ".join(str(m.get("value")) for m in item.get("metadata") or () if isinstance(m, dict))
    raw = item.get("content")
    # `content=true` gives each posting's description as escaped HTML, and its departments.
    content = plain(html.unescape(raw), 40_000) if isinstance(raw, str) and raw else ""
    teams = [d.get("name") for d in item.get("departments") or () if isinstance(d, dict)]
    team = next((t for t in teams if isinstance(t, str) and t), None)
    return Posting(
        source="greenhouse",
        title=title,
        employer=item.get("company_name") or q.employer,
        url=url,
        ref=ref(page, f"Greenhouse posting {item.get('id')}"),
        place=place if isinstance(place, str) else None,
        remote=is_remote(place) or "remote" in kinds.casefold(),
        pay=_described(content, place if isinstance(place, str) else None, q),
        posted=from_iso(item.get("first_published")) or from_iso(item.get("updated_at")),
        closes=from_iso(item.get("application_deadline")),
        own=True,
        team=team,
        text=f"{kinds} {team or ''} {content[:1500]}",
        **_whole(content, q),
        ident=f"greenhouse:{item.get('id')}",
    )


def greenhouse(page: Page, q: JobQuery) -> Found:
    body = json_body(page)
    items = body.get("jobs") if isinstance(body, dict) else None
    rows = tuple(
        r for i in items or () if isinstance(i, dict) and (r := _greenhouse_row(page, i, q))
    )
    meta = body.get("meta") if isinstance(body, dict) else None
    total = meta.get("total") if isinstance(meta, dict) else None
    return Found(rows, total if isinstance(total, int) else len(rows))


def _lever_pay(item: dict[str, Any], place: str | None, q: JobQuery) -> Pay | None:
    salary = item.get("salaryRange")
    if isinstance(salary, dict) and (period := _LEVER_PERIODS.get(str(salary.get("interval")))):
        low, high = amount(salary.get("min")), amount(salary.get("max"))
        currency = str(salary.get("currency") or "USD")
        if low is not None or high is not None:
            return numbers(low, high, period, range_text(low, high, period), currency)
    text = f"{item.get('additionalPlain') or ''}\n{item.get('descriptionPlain') or ''}"
    return _described(text, place, q)


def _lever_row(page: Page, item: dict[str, Any], q: JobQuery) -> Posting | None:
    title, url = item.get("text"), item.get("hostedUrl")
    if not isinstance(title, str) or not isinstance(url, str):
        return None
    categories = item.get("categories") or {}
    places = categories.get("allLocations") or [categories.get("location")]
    place = " | ".join(str(p) for p in places if p) or None
    team = " ".join(str(categories.get(k) or "") for k in ("team", "department", "commitment"))
    named = categories.get("team") or categories.get("department")
    return Posting(
        source="lever",
        title=title,
        employer=q.employer,
        url=url,
        ref=ref(page, f"Lever posting {item.get('id')}"),
        place=place,
        remote=item.get("workplaceType") == "remote" or is_remote(place),
        pay=_lever_pay(item, place, q),
        posted=from_millis(item.get("createdAt")),
        own=True,
        team=named if isinstance(named, str) and named else None,
        text=f"{team} {plain(item.get('descriptionPlain'))}",
        **_whole(plain(item.get("descriptionPlain"), 40_000), q),
        ident=f"lever:{item.get('id')}",
    )


def lever(page: Page, q: JobQuery) -> Found:
    body = json_body(page)
    items = body if isinstance(body, list) else []
    rows = tuple(r for i in items if isinstance(i, dict) and (r := _lever_row(page, i, q)))
    next_url = None
    if len(items) >= LEVER_PAGE:
        skip = int(m[1]) if (m := re.search(r"[?&]skip=(\d+)", page.target.url)) else 0
        next_url = re.sub(r"&skip=\d+", "", page.target.url) + f"&skip={skip + LEVER_PAGE}"
    return Found(rows, None, next_url)


def _ashby_pay(item: dict[str, Any], place: str | None, q: JobQuery) -> Pay | None:
    compensation = item.get("compensation") or {}
    for part in compensation.get("summaryComponents") or ():
        if not isinstance(part, dict) or part.get("compensationType") != "Salary":
            continue
        period = _ASHBY_PERIODS.get(str(part.get("interval")))
        low, high = amount(part.get("minValue")), amount(part.get("maxValue"))
        if period and (low is not None or high is not None):
            currency = str(part.get("currencyCode") or "USD")
            return numbers(low, high, period, range_text(low, high, period), currency)
    summary = compensation.get("compensationTierSummary")
    if isinstance(summary, str) and (pay := parse_pay(summary)) is not None:
        return pay
    # A board without structured pay may still state it in the posting's description.
    described = item.get("descriptionPlain")
    return _described(described, place, q) if isinstance(described, str) else None


def _ashby_row(page: Page, item: dict[str, Any], q: JobQuery) -> Posting | None:
    title, url = item.get("title"), item.get("jobUrl")
    if not isinstance(title, str) or not isinstance(url, str) or item.get("isListed") is False:
        return None
    extra = [s.get("location") for s in item.get("secondaryLocations") or () if isinstance(s, dict)]
    place = " | ".join(str(p) for p in (item.get("location"), *extra) if p) or None
    kinds = " ".join(str(item.get(k) or "") for k in ("department", "team", "employmentType"))
    return Posting(
        source="ashby",
        title=title,
        employer=q.employer,
        url=url,
        ref=ref(page, f"Ashby posting {item.get('id')}"),
        place=place,
        # The workplace type, when stated, outranks the older flag: OpenAI's "IP Infrastructure"
        # page said "Location Type Hybrid" (2026-11-26) while its row read remote.
        remote=item.get("workplaceType") == "Remote"
        if item.get("workplaceType")
        else bool(item.get("isRemote")),
        pay=_ashby_pay(item, place, q),
        posted=from_iso(item.get("publishedAt")),
        own=True,
        team=next(
            (v for k in ("team", "department") if isinstance(v := item.get(k), str) and v), None
        ),
        text=f"{kinds} {plain(item.get('descriptionPlain'))}",
        **_whole(plain(item.get("descriptionPlain"), 40_000), q),
        ident=f"ashby:{item.get('id')}",
    )


def ashby(page: Page, q: JobQuery) -> Found:
    body = json_body(page)
    items = body.get("jobs") if isinstance(body, dict) else None
    rows = tuple(r for i in items or () if isinstance(i, dict) and (r := _ashby_row(page, i, q)))
    return Found(rows, len(rows))


def _remoteok_row(page: Page, item: dict[str, Any]) -> Posting | None:
    title, url = item.get("position"), item.get("url")
    if not isinstance(title, str) or not isinstance(url, str):
        return None
    # The API spells its own host "remoteOK.com"; links are kept on the canonical name.
    parts = urlsplit(url)
    url = parts._replace(netloc=parts.netloc.casefold()).geturl()
    low, high = amount(item.get("salary_min")), amount(item.get("salary_max"))
    location = item.get("location") if isinstance(item.get("location"), str) else ""
    raw_tags = item.get("tags")
    tags = raw_tags if isinstance(raw_tags, list) else []
    return Posting(
        source="remoteok",
        title=title,
        employer=item.get("company") if isinstance(item.get("company"), str) else None,
        url=url,
        ref=ref(page, f"Remote OK posting {item.get('id')}"),
        place=f"Remote · {location}" if location else "Remote",
        remote=True,
        pay=numbers(low, high, "year", range_text(low, high, "year")) if low or high else None,
        posted=from_iso(item.get("date")),
        text=f"{' '.join(str(t) for t in tags)} {plain(item.get('description'))}",
        ident=f"remoteok:{item.get('id')}",
    )


def remoteok(page: Page, q: JobQuery) -> Found:
    body = json_body(page)
    items = (
        [i for i in body if isinstance(i, dict) and "position" in i]
        if isinstance(body, list)
        else []
    )
    rows = tuple(r for i in items if (r := _remoteok_row(page, i)))
    return Found(rows, len(items))
