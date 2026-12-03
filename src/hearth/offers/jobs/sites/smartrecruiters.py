"""SmartRecruiters: an employer's own board, asked after Greenhouse, Ashby and Lever.

Measured 2026-11-26 through the public reader: `api.smartrecruiters.com/v1/companies/<name>/
postings?limit=100` answers a plain GET with JSON (`totalFound`, `offset`, `limit` and a
`content` list: name, location with remote and hybrid flags, `releasedDate`, company name);
the list states no pay. A company the system does not know answers 200 with `totalFound` 0,
not 404, so an empty feed means no board here. Recruitee, Workable and BambooHR could not be
checked with a real tenant (their own names answered 404, 404 and a redirect to the vendor's
home page), and Eightfold's address needs the employer's own host and domain, which the
lower-cased name does not give; none of them is asked.
"""

import re
from typing import Any

from hearth.offers.jobs.contracts import JobQuery, Posting
from hearth.offers.jobs.pages import Found, Page, from_iso, json_body, ref

PAGE = 100


def _part(item: dict[str, Any], key: str) -> dict[str, Any]:
    value = item.get(key)
    return value if isinstance(value, dict) else {}


def _place(location: dict[str, Any]) -> str | None:
    city, region = location.get("city"), location.get("region")
    named = ", ".join(str(p) for p in (city, region) if isinstance(p, str) and p)
    return named or (location.get("fullLocation") or None)


def _row(page: Page, item: dict[str, Any], employer: str | None) -> Posting | None:
    title, ident = item.get("name"), item.get("id")
    company = _part(item, "company")
    board = company.get("identifier")
    if not isinstance(title, str) or not isinstance(ident, str) or not isinstance(board, str):
        return None
    location = _part(item, "location")
    labels = " ".join(
        str(part.get("label") or "")
        for key in ("department", "function", "experienceLevel", "typeOfEmployment")
        if isinstance(part := item.get(key), dict)
    )
    return Posting(
        source="smartrecruiters",
        title=title,
        employer=company.get("name") or employer,
        url=f"https://jobs.smartrecruiters.com/{board}/{ident}",
        ref=ref(page, f"SmartRecruiters posting {ident}"),
        place=_place(location),
        remote=bool(location.get("remote")),
        posted=from_iso(item.get("releasedDate")),
        own=True,
        team=_part(item, "department").get("label") or None,
        text=labels,
        ident=f"smartrecruiters:{ident}",
    )


def postings(page: Page, q: JobQuery) -> Found:
    body = json_body(page)
    items = body.get("content") if isinstance(body, dict) else None
    rows = tuple(r for i in items or () if isinstance(i, dict) and (r := _row(page, i, q.employer)))
    total = body.get("totalFound") if isinstance(body, dict) else None
    offset = int(m[1]) if (m := re.search(r"[?&]offset=(\d+)", page.target.url)) else 0
    next_url = None
    if isinstance(total, int) and offset + PAGE < total and rows:
        next_url = re.sub(r"&offset=\d+", "", page.target.url) + f"&offset={offset + PAGE}"
    return Found(rows, total if isinstance(total, int) else len(rows), next_url)
