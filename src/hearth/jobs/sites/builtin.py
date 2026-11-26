"""Built In and ZipRecruiter search pages.

Built In (measured 2026-11-26) renders each card as Markdown: the company link, a
`## [title](/job/<slug>/<id>)` heading, then short lines (age, workplace, place, pay such as
"173K-255K Annually", level). The exact publication time of each card is in the page's own
`job_board_view` tracking call, keyed by the job id; JSON-LD carries a short description. It
states no total and shows 25 cards a page.

ZipRecruiter streams its cards as Next.js data (`"jobCards":[...]`): title, company, place,
active flag, posting time and pay with a `visible` flag. Hidden pay is the site's estimate and
is not kept. Its pay intervals 1, 4 and 5 showed as /hr, /mo and /yr on the page; others are
left unread.
"""

import re
from datetime import UTC, datetime
from typing import Any

from hearth.homes.pages import ld_items
from hearth.jobs.contracts import JobQuery, Pay, Period, Posting
from hearth.jobs.pages import Found, Page, count, flight, from_iso, plain, ref, scripts, value_after
from hearth.jobs.pay import amount, numbers, parse_pay
from hearth.jobs.places import cities, is_remote

_HEADING = re.compile(
    r"^## \[(?P<title>.+?)\]\((?P<url>https://builtin\.com/job/[^)\s]+/(?P<id>\d+))\)\s*$", re.M
)
_COMPANY = re.compile(r"^\[(?P<name>[^\[\]]+)\]\(https://builtin\.com/company/[^)\s]+\)\s*$", re.M)
_PUBLISHED = re.compile(r"'id':(\d+),'published_date':'([0-9T:-]+)'")
_PAY = re.compile(r"\d+K?\s*-\s*\d+K?\s+(?:Annually|Hourly|Monthly)|\$", re.I)
_WORKPLACE = re.compile(r"^(?:In-Office|Hybrid|Remote)(?: or (?:In-Office|Hybrid|Remote))*$")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|&])")
_PAGE_SIZE = 25


def _unescape(text: str) -> str:
    return _ESCAPE.sub(r"\1", text).strip()


def _descriptions(page: Page) -> dict[str, str]:
    found: dict[str, str] = {}
    for item in ld_items(page.snapshot) if page.snapshot else ():
        graph = item.get("@graph", [item]) if isinstance(item, dict) else []
        for node in graph:
            for entry in node.get("itemListElement", ()) if isinstance(node, dict) else ():
                if isinstance(entry, dict) and isinstance(entry.get("url"), str):
                    found[entry["url"]] = plain(entry.get("description"))
    return found


def _lines(block: str) -> list[str]:
    stop = _COMPANY.search(block)
    body = block[: stop.start()] if stop else block
    return [_unescape(line) for line in body.splitlines() if line.strip()]


def _builtin_row(page: Page, match: re.Match[str], block: str, extra: dict[str, Any]) -> Posting:
    lines = _lines(block)
    workplace = next((x for x in lines if _WORKPLACE.match(x)), "")
    place = next((x for x in lines if cities(x) or x in {"United States", "US", "USA"}), None)
    pay = next((x for x in lines if _PAY.search(x) and "level" not in x), None)
    level = next((x for x in lines if x.endswith(" level")), "")
    ident = match["id"]
    return Posting(
        source="builtin",
        title=_unescape(match["title"]),
        employer=extra["employer"],
        url=match["url"],
        ref=ref(page, f"Built In card {ident}"),
        place=place,
        remote="Remote" in workplace or is_remote(place),
        pay=parse_pay(pay) if pay else None,
        posted=extra["dates"].get(ident),
        text=f"{workplace} {level} {extra['descriptions'].get(match['url'], '')}",
        ident=f"builtin:{ident}",
    )


def builtin(page: Page, q: JobQuery) -> Found:
    markdown = page.doc.markdown
    tracking = " ".join(t for _, t in scripts(page.snapshot) if "job_board_view" in t)
    dates = {i: from_iso(d) for i, d in _PUBLISHED.findall(tracking)}
    descriptions = _descriptions(page)
    headings = list(_HEADING.finditer(markdown))
    rows = []
    for index, match in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(markdown)
        before = list(
            _COMPANY.finditer(markdown, headings[index - 1].end() if index else 0, match.start())
        )
        employer = _unescape(before[-1]["name"]) if before else None
        extra = {"employer": employer, "dates": dates, "descriptions": descriptions}
        rows.append(_builtin_row(page, match, markdown[match.end() : end], extra))
    next_url = None
    if len(rows) >= _PAGE_SIZE:
        number = int(m[1]) if (m := re.search(r"[?&]page=(\d+)", page.target.url)) else 1
        base = re.sub(r"&page=\d+", "", page.target.url)
        next_url = f"{base}&page={number + 1}"
    return Found(tuple(rows), None, next_url)


_ZIP_PERIODS: dict[int, Period] = {1: "hour", 4: "month", 5: "year"}
_ZIP_WORDS = {"hour": "an hour", "month": "a month", "year": "a year"}


def _zip_pay(data: Any) -> Pay | None:
    if not isinstance(data, dict) or not (data.get("metadata") or {}).get("visible"):
        return None
    interval = data.get("interval")
    period = _ZIP_PERIODS.get(interval) if isinstance(interval, int) else None
    low, high = data.get("min"), data.get("max")
    if period is None or not isinstance(low, (int, float)) or not isinstance(high, (int, float)):
        return None
    words = f"${low:,}" if low == high else f"${low:,} - ${high:,}"
    return numbers(amount(low), amount(high), period, f"{words} {_ZIP_WORDS[period]}")


def _zip_row(page: Page, card: dict[str, Any]) -> Posting | None:
    title, path = card.get("title"), card.get("rawCanonicalZipJobPageUrl")
    if not isinstance(title, str) or not isinstance(path, str) or not path.startswith("/"):
        return None
    where = card.get("location") or {}
    city, state = where.get("city"), where.get("stateCode")
    place = f"{city}, {state}" if city and state else where.get("displayName")
    status = card.get("status") or {}
    seconds = str((status.get("postedAtUtc") or {}).get("seconds", "")).removeprefix("$n")
    posted = datetime.fromtimestamp(int(seconds), UTC).date() if seconds.isdigit() else None
    remote = any(t.get("name") == 2 for t in card.get("locationTypes") or () if isinstance(t, dict))
    return Posting(
        source="ziprecruiter",
        title=title,
        employer=(card.get("company") or {}).get("name"),
        url=f"https://www.ziprecruiter.com{path}",
        ref=ref(page, f"ZipRecruiter card {card.get('openSeatId', '')}"),
        place=place if isinstance(place, str) else None,
        remote=remote,
        pay=_zip_pay(card.get("pay")),
        posted=posted,
        closed=None if status.get("isActive", True) else "ZipRecruiter marks it inactive",
        text=plain(card.get("shortDescription")),
        ident=f"ziprecruiter:{card.get('openSeatId') or path}",
    )


def ziprecruiter(page: Page, q: JobQuery) -> Found:
    cards = value_after(flight(page.snapshot), '"jobCards":') or []
    rows = tuple(r for c in cards if isinstance(c, dict) and (r := _zip_row(page, c)))
    total = count(page.doc.title)
    next_url = None
    if total and rows and total > len(rows):
        number = int(m[1]) if (m := re.search(r"[?&]page=(\d+)", page.target.url)) else 1
        if total > number * len(rows):
            next_url = re.sub(r"&page=\d+", "", page.target.url) + f"&page={number + 1}"
    return Found(rows, total, next_url)
