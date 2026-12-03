"""Read a shown posting's own record or page: for pay its list did not state, or stated as a
job site's chip, and to see whether the posting is still open.

Greenhouse's board list has no pay. Measured 2026-11-26: a posting on a Greenhouse-hosted
board (`job-boards.greenhouse.io/<board>/jobs/<id>`) states its pay in its record
(`/v1/boards/<board>/jobs/<id>?pay_transparency=true`, `pay_input_ranges` such as "Annual
Salary:" 32000000 - 48500000 cents, and the same words in `content`); a posting on the
employer's own careers site does not (Stripe 8417797: no "$" in `content`, no
`pay_input_ranges`), while its page there says "The annual US base salary range for this role
is $224,000 - $336,000". So a hosted posting's record is read, else the employer's page.
Ashby and Lever feeds already carry each posting's whole description and structured pay, and
their per-posting records add nothing, so they are not read again.

A job site's chip can merge what the posting keeps apart (2026-11-26: Microsoft's
"$119,800 - $261,000" for a U.S. range and a Bay Area and New York range; Expedia's top was a
performance ceiling; an electrician's chip $30 - $60 an hour against $38 - $70 in the body).
So a shown row priced by a SimplyHired or Built In chip has that site's posting page read
(Indeed's pages answer with a Cloudflare challenge and are not asked), and one read serves
every shown row of the same employer with the same chip: Microsoft's rows share one chip per
level. At most 8 reads, two at a time, records before pages, each started only while 20
seconds of the call remain. The words are read for pay, the open state and the experience
asked; they are never kept on a row or shown.
"""

import asyncio
import html
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from hearth.engine.http_first.rescue import cancel_and_join
from hearth.models import Document
from hearth.offers.cars.contracts import Coverage, ReadTarget
from hearth.offers.cars.source_reads import REDIRECT_LEFT, wall_status
from hearth.offers.jobs import analysis
from hearth.offers.jobs.contracts import Job, Pay, Posting
from hearth.offers.jobs.pages import plain
from hearth.offers.jobs.pay import range_text
from hearth.offers.jobs.pay_words import period_in
from hearth.offers.jobs.ranges import body_text, for_place
from hearth.offers.jobs.text import employer_key

READS = 8
_BODY_CAP = 60_000
# Fewer words than this: an app shell, not a posting (Costco's careers page read 176 words
# with no posting; Databricks' postings read 585 to 650, 2026-11-26).
_APP_WORDS = 150
_FAILED = {"timeout": "timeout", "http_404": "gone", "not_found": "gone", "dns": "no such host"}
_AT_ONCE = 2
ROOM_S = 20.0
_READ_S = 30.0
_HOSTED = frozenset(("job-boards.greenhouse.io", "boards.greenhouse.io"))
_BOARD = re.compile(r"/v1/boards/([^/?#]+)/jobs")
type Read = Callable[[ReadTarget], Awaitable[Document]]


_CHIP_SITES = frozenset(("indeed", "simplyhired", "builtin", "remoteok"))
_READABLE = ("simplyhired", "builtin")


@dataclass(frozen=True)
class Want:
    key: str
    target: ReadTarget
    # Records (small JSON) before chip rows' pages before pages of rows without pay.
    cost: int
    # Rows of one employer with one chip share the read.
    group: str = ""


@dataclass(frozen=True)
class Body:
    """What a posting read gave: its own words, a record's ranges, whether it says it closed."""

    text: str
    record: Pay | None = None
    closed: bool = False


def _want(key: str, head: Posting) -> Want | None:
    if head.source != "greenhouse" or not head.own or not head.ident:
        return None
    if (urlsplit(head.url).hostname or "") not in _HOSTED:
        page = ReadTarget(source="posting_page", url=head.url, role="detail")
        return Want(key, page, 1)
    board = _BOARD.search(head.ref.url)
    if board is None:
        return None
    ident = head.ident.removeprefix("greenhouse:")
    url = (
        f"https://boards-api.greenhouse.io/v1/boards/{board[1]}/jobs/{ident}?pay_transparency=true"
    )
    return Want(key, ReadTarget(source="greenhouse_posting", url=url, role="detail"), 0)


def group_of(job: Job) -> str | None:
    """The read a shown row's pay can come from: its employer and job site chip, or itself."""
    stated = analysis.pay(job)
    if stated is not None and (stated.from_posting or not _chip(job, stated)):
        return None
    if stated is None:
        return f"row|{job.key}"
    employer = employer_key(next((p.employer for p in job.postings if p.employer), ""))
    return f"chip|{employer}|{stated.low}|{stated.high}|{stated.period}"


def _chip(job: Job, stated: Pay) -> bool:
    return next((p.source for p in job.postings if p.pay is stated), "") in _CHIP_SITES


def _page_want(job: Job, group: str) -> Want | None:
    page = next((p for site in _READABLE for p in job.postings if p.source == site), None)
    if page is None:
        return None
    target = ReadTarget(source="posting_page", url=page.url, role="detail")
    return Want(job.key, target, 1 if group.startswith("chip") else 2, group)


NOT_KNOWN = "(description not read)"


def unknown_wants(jobs: Sequence[Job], room: int) -> tuple[Want, ...]:
    """Pages of rows whose feature is not known from their listing, while reads are left."""
    found = (
        _page_want(job, f"feature|{job.key}")
        for job in jobs
        if job.reason and job.reason.endswith(NOT_KNOWN)
    )
    picked = [w for w in found if w is not None][: max(room, 0)]
    return tuple(Want(w.key, w.target, 3, w.group) for w in picked)


def wanted(jobs: Sequence[Job], limit: int) -> tuple[Want, ...]:
    """One read for each employer posting or job site page worth reading, shown rows first.

    A chip group read once serves every matching row in it, so chip groups beyond the shown
    rows are read too while the cap allows, the largest first.
    """
    found: dict[str, Want] = {}
    size: dict[str, int] = {}
    for index, job in enumerate(jobs):
        group = group_of(job)
        if group is None:
            continue
        size[group] = size.get(group, 0) + 1
        if group in found or (index >= limit and not group.startswith("chip")):
            continue
        own = _want(job.key, job.postings[0]) if analysis.pay(job) is None else None
        want = Want(own.key, own.target, own.cost, group) if own else _page_want(job, group)
        if want is not None:
            found[group] = want
    shown = {group_of(j) for j in jobs[:limit]}
    order = sorted(found.values(), key=lambda w: (w.group not in shown, w.cost, -size[w.group]))
    return tuple(order)[:READS]


def _ranges(body: dict[str, Any]) -> Pay | None:
    for item in body.get("pay_input_ranges") or ():
        if not isinstance(item, dict):
            continue
        low, high = item.get("min_cents"), item.get("max_cents")
        if not isinstance(low, int) or not isinstance(high, int) or not 0 < low <= high:
            continue
        low_d, high_d = Decimal(low) / 100, Decimal(high) / 100
        period = period_in(str(item.get("title") or "")) or ("year" if low_d >= 20_000 else None)
        if period is None:
            continue
        currency = str(item.get("currency_type") or "USD")
        text = range_text(low_d, high_d, period) + ("" if currency == "USD" else f" {currency}")
        return Pay(text=text, low=low_d, high=high_d, period=period, currency=currency)
    return None


# What a job site's page says once the posting has gone (SimplyHired, 2026-11-26: "The job
# you are trying to view has expired.").
_EXPIRED = re.compile(
    r"job you are trying to view has expired|no longer accepting applications|"
    r"job (?:posting )?(?:is no longer available|has expired|has been closed)|"
    r"position has been filled",
    re.I,
)


def body_from(target: ReadTarget, doc: Document) -> Body | None:
    """The posting's own words from a read record or page, or None when it gave none."""
    if not doc.ok:
        return None
    if target.source != "greenhouse_posting":
        text = body_text(target.source, target.url, doc.markdown)[:_BODY_CAP]
        return Body(text=text, closed=bool(_EXPIRED.search(doc.markdown[:2000])))
    try:
        record = json.loads(doc.markdown)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    # The record's content is escaped HTML; `plain` drops its tags, e-mails and phones.
    content = html.unescape(str(record.get("content") or ""))
    return Body(text=plain(content, _BODY_CAP), record=_ranges(record))


def pay_from(target: ReadTarget, doc: Document) -> Pay | None:
    """The pay a posting's record or page states for no particular place, or None."""
    body = body_from(target, doc)
    if body is None:
        return None
    return body.record or for_place(body.text, (), None)


def why_not(target: ReadTarget, doc: Document) -> str | None:
    """Why a posting's own read showed no posting to take pay from, in a few words."""
    if wall_status(doc):
        return "refused"
    if doc.error == REDIRECT_LEFT:
        return "redirected off the site"
    if not doc.ok:
        kind = doc.block.kind if doc.block else doc.status
        return _FAILED.get(kind, kind.replace("_", " "))
    # An app shell shows a reader almost no text. The posting's own heading is no test: Databricks'
    # pages head "Sr. Software Engineer (L5)" for the board's "Senior Software Engineer -
    # Backend Infrastructure" and are whole postings of 585 to 650 words (2026-11-26).
    if target.source == "posting_page" and len(doc.markdown.split()) < _APP_WORDS:
        return "the employer's page is an app"
    return None


def _coverage(want: Want, doc: Document | None, body: Body | None, missing: str = "") -> Coverage:
    target = want.target
    pay = (body.record or for_place(body.text, (), None)) if body is not None else None
    why = why_not(target, doc) if doc is not None and pay is None else None
    if doc is None:
        reason, status = f"Not read: {missing}.", "skipped"
    elif body is not None and body.closed:
        reason, status = "Says it has expired.", "ok"
    elif why is not None:
        reason, status = f"Not read: {why}.", "refused" if why == "refused" else "error"
    else:
        reason, status = ("States pay." if pay else "States no pay."), "ok"
    when = doc.fetched_at if doc else None
    return Coverage(
        source=target.source, url=target.url, read_at=when, status=status, reason=reason
    )


async def read_together[T](*reads: Awaitable[T]) -> list[T]:
    """Gather reads in input order, joining every sibling if one raises."""
    tasks = [asyncio.ensure_future(read) for read in reads]
    try:
        # Waiting for a completion leaves cancellation to the owner below. Forwarding it
        # through gather first would cancel a slow sibling twice during its finalizer.
        for completed in asyncio.as_completed(tasks):
            await completed
    except BaseException:
        await cancel_and_join(tasks)
        raise
    return [task.result() for task in tasks]


async def read_bodies(
    wants: Sequence[Want], read: Read, left: Callable[[], float]
) -> tuple[dict[str, Body], tuple[Coverage, ...]]:
    """What each read gave, by the group it serves, and one coverage record per read."""
    gate = asyncio.Semaphore(_AT_ONCE)

    async def one(want: Want) -> tuple[Want, Body | None, Coverage]:
        async with gate:
            if left() < ROOM_S:
                return want, None, _coverage(want, None, None, "too little time left")
            try:
                async with asyncio.timeout(min(_READ_S, left())):
                    doc = await read(want.target)
            except TimeoutError:
                return want, None, _coverage(want, None, None, "timeout")
            body = await asyncio.to_thread(body_from, want.target, doc)
            return want, body, await asyncio.to_thread(_coverage, want, doc, body)

    done = await read_together(*(one(w) for w in wants))
    bodies = {want.group or want.key: body for want, body, _ in done if body is not None}
    return bodies, tuple(c for _, _, c in done)
