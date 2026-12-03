"""Built In search pages.

Built In (measured 2026-11-26) renders each card as Markdown: the company link, a
`## [title](/job/<slug>/<id>)` heading, then short lines (age, workplace, place, pay such as
"173K-255K Annually", level). The exact publication time of each card is in the page's own
`job_board_view` tracking call, keyed by the job id; JSON-LD carries a short description. It
states no total and shows 25 cards a page.
"""

import re
from typing import Any

from hearth.offers.homes.pages import ld_items
from hearth.offers.jobs.contracts import JobQuery, Posting
from hearth.offers.jobs.listing_links import employer_posting
from hearth.offers.jobs.pages import Found, Page, from_iso, plain, ref, scripts
from hearth.offers.jobs.pay import parse_pay
from hearth.offers.jobs.places import cities, is_remote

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
        employer_url=employer_posting(extra["employer"], description="\n".join(lines)),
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
