"""Indeed and SimplyHired search pages: both carry their result cards as page data.

Indeed (measured 2026-11-26) assigns `window.mosaic.providerData["mosaic-provider-jobcards"]`
in the `mosaic-data` script: title, company, place, the pay line it shows with its numbers,
dates and an `expired` flag. Its "30+ days ago" follows `createDate`, not `pubDate`, so the
posting date is `createDate`. SimplyHired (an Indeed site) puts the same kind of card in
`__NEXT_DATA__` with `resultCount` and a cursor per further page.

Indeed answers its further pages (`&start=10`) to an anonymous reader with a redirect to its
sign-in page (`secure.indeed.com/auth?...branding=page-two-signin`, measured 2026-11-26), and
that redirect was the "Read failed: network" of 16 of 26 job calls. Only the first page is
read, and the source line says the rest needs a sign-in.
"""

import re
from typing import Any
from urllib.parse import quote, urlencode

from hearth.offers.homes.pages import json_script
from hearth.offers.jobs.contracts import JobQuery, Posting
from hearth.offers.jobs.listing_links import employer_posting
from hearth.offers.jobs.pages import Found, Page, from_millis, plain, ref, scripts, value_after
from hearth.offers.jobs.pay import parse_pay
from hearth.offers.jobs.places import is_remote

_CARDS = re.compile(r'providerData\["mosaic-provider-jobcards"\]\s*=\s*')
_TOTAL = re.compile(r'"totalJobCount"\s*:\s*(\d+)')
_SIGN_IN = "Indeed sends further pages to its sign-in page"
# Only pay the posting states is kept: a line or source that says "estimated" is not.
_ESTIMATE = re.compile(r"\bestimat", re.I)


def _pay_text(item: dict[str, Any]) -> str | None:
    snippet = item.get("salarySnippet") or {}
    text = snippet.get("text") if isinstance(snippet, dict) else None
    if not isinstance(text, str) or _ESTIMATE.search(text):
        return None
    source = str(snippet.get("source") or "")
    return None if "ESTIMAT" in source.upper() else text


def _indeed_row(page: Page, item: dict[str, Any]) -> Posting | None:
    key, title = item.get("jobkey"), item.get("displayTitle") or item.get("title")
    if not isinstance(key, str) or not isinstance(title, str):
        return None
    employer = item.get("company") if isinstance(item.get("company"), str) else None
    place = item.get("formattedLocation")
    pay_text = _pay_text(item)
    types = " ".join(str(t) for t in item.get("jobTypes") or ())
    return Posting(
        source="indeed",
        title=title,
        employer=employer,
        employer_url=employer_posting(
            employer, item.get("viewJobLink"), item.get("link"), description=item.get("snippet")
        ),
        url=f"https://www.indeed.com/viewjob?jk={quote(key)}",
        ref=ref(page, f"Indeed card {key}"),
        place=place if isinstance(place, str) else None,
        remote=bool(item.get("remoteLocation")) or is_remote(place),
        pay=parse_pay(pay_text) if pay_text else None,
        posted=from_millis(item.get("createDate")) or from_millis(item.get("pubDate")),
        closed="Indeed marks it expired" if item.get("expired") else None,
        text=f"{plain(item.get('snippet'))} {types}",
        ident=f"indeed:{key}",
    )


def indeed(page: Page, q: JobQuery) -> Found:
    text = next((t for a, t in scripts(page.snapshot) if a.get("id") == "mosaic-data"), "")
    match = _CARDS.search(text)
    data = value_after(text, match[0]) if match else None
    model = (data or {}).get("metaData", {}).get("mosaicProviderJobCardsModel", {})
    items = model.get("results") or []
    rows = tuple(r for item in items if isinstance(item, dict) and (r := _indeed_row(page, item)))
    total = int(m[1]) if (m := _TOTAL.search(text)) else None
    more = total is not None and total > len(rows)
    return Found(rows, total, None, stop=_SIGN_IN if more else None)


def _simply_row(page: Page, item: dict[str, Any]) -> Posting | None:
    key, title = item.get("jobKey"), item.get("title")
    if not isinstance(key, str) or not isinstance(title, str):
        return None
    employer = item.get("company") if isinstance(item.get("company"), str) else None
    place = item.get("location") if isinstance(item.get("location"), str) else None
    pay = item.get("salaryInfo")
    tags = (
        *item.get("requirements", ()),
        *item.get("jobTypes", ()),
        *item.get("uncategorized", ()),
    )
    remote = any("remote" in str(a).casefold() for a in item.get("remoteAttributes") or ())
    return Posting(
        source="simplyhired",
        title=title,
        employer=employer,
        employer_url=employer_posting(
            employer, item.get("botUrl"), description=item.get("snippet")
        ),
        url=f"https://www.simplyhired.com/job/{quote(key)}",
        ref=ref(page, f"SimplyHired card {key[:24]}"),
        place=place,
        remote=remote or is_remote(place),
        pay=parse_pay(pay) if isinstance(pay, str) and not _ESTIMATE.search(pay) else None,
        posted=from_millis(item.get("dateOnIndeed")),
        text=f"{plain(item.get('snippet'))} {' '.join(str(t) for t in tags)}",
        ident=f"simplyhired:{key}",
    )


def simplyhired(page: Page, q: JobQuery) -> Found:
    data = json_script(page.snapshot, "__NEXT_DATA__") if page.snapshot else None
    props = (data or {}).get("props", {}).get("pageProps", {})
    items = props.get("jobs") or []
    rows = tuple(r for item in items if isinstance(item, dict) and (r := _simply_row(page, item)))
    total = props.get("resultCount") if isinstance(props.get("resultCount"), int) else None
    current = (
        props.get("currentPageNumber") if isinstance(props.get("currentPageNumber"), int) else 1
    )
    cursor = (props.get("pageCursors") or {}).get(str(current + 1))
    next_url = None
    if isinstance(cursor, str) and total and total > len(rows) * current:
        base = re.sub(r"&cursor=[^&]*", "", page.target.url)
        next_url = f"{base}&{urlencode({'cursor': cursor})}"
    return Found(rows, total, next_url)
