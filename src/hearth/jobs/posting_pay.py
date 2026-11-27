"""Pay from a shown posting's own record or page, when the board's list states none.

Greenhouse's board list has no pay. Measured 2026-11-26: a posting on a Greenhouse-hosted
board (`job-boards.greenhouse.io/<board>/jobs/<id>`) states its pay in its record
(`/v1/boards/<board>/jobs/<id>?pay_transparency=true`, `pay_input_ranges` such as "Annual
Salary:" 32000000 - 48500000 cents, and the same words in `content`); a posting on the
employer's own careers site does not (Stripe 8417797: no "$" in `content`, no
`pay_input_ranges`), while its page there says "The annual US base salary range for this role
is $224,000 - $336,000". So a hosted posting's record is read, else the employer's page.
Ashby and Lever feeds already carry each posting's whole description and structured pay, and
their per-posting records add nothing, so they are not read again.

At most 8 reads, two at a time, records before pages, each started only while 20 seconds of
the call remain. Only the pay is taken; a description is never kept or shown.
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

from hearth.cars.contracts import Coverage, ReadTarget
from hearth.cars.source_reads import REDIRECT_LEFT, wall_status
from hearth.jobs import analysis
from hearth.jobs.contracts import Job, Pay, Posting
from hearth.jobs.pages import plain
from hearth.jobs.pay import range_text
from hearth.jobs.pay_words import period_in, stated_pay
from hearth.models import Document

READS = 8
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


@dataclass(frozen=True)
class Want:
    key: str
    target: ReadTarget
    # Records (small JSON) are read before pages.
    cost: int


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


def wanted(jobs: Sequence[Job], limit: int) -> tuple[Want, ...]:
    """The shown rows whose employer posting may state the pay their list did not."""
    found = [
        want
        for job in jobs[:limit]
        if analysis.pay(job) is None and (want := _want(job.key, job.postings[0]))
    ]
    return tuple(sorted(found, key=lambda w: w.cost))[:READS]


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


def pay_from(target: ReadTarget, doc: Document) -> Pay | None:
    """The pay a posting's record or page states, or None."""
    if not doc.ok:
        return None
    if target.source != "greenhouse_posting":
        return stated_pay(doc.markdown)
    try:
        body = json.loads(doc.markdown)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    # The record's content is escaped HTML; `plain` drops its tags, e-mails and phones.
    content = html.unescape(str(body.get("content") or ""))
    return _ranges(body) or stated_pay(plain(content, 60_000))


def with_pay(job: Job, pay: Pay) -> Job:
    head = job.postings[0]
    marked = head.model_copy(update={"pay": pay.model_copy(update={"from_posting": True})})
    return job.model_copy(update={"postings": (marked, *job.postings[1:])})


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


def _coverage(want: Want, doc: Document | None, pay: Pay | None, missing: str = "") -> Coverage:
    target = want.target
    why = why_not(target, doc) if doc is not None and pay is None else None
    if doc is None:
        reason, status = f"Not read: {missing}.", "skipped"
    elif why is not None:
        reason, status = f"Not read: {why}.", "refused" if why == "refused" else "error"
    else:
        reason, status = ("States pay." if pay else "States no pay."), "ok"
    when = doc.fetched_at if doc else None
    return Coverage(
        source=target.source, url=target.url, read_at=when, status=status, reason=reason
    )


async def read_pay(
    wants: Sequence[Want], read: Read, left: Callable[[], float]
) -> tuple[dict[str, Pay], tuple[Coverage, ...]]:
    """Pay by job key, and one coverage record per posting asked."""
    gate = asyncio.Semaphore(_AT_ONCE)

    async def one(want: Want) -> tuple[Want, Pay | None, Coverage]:
        async with gate:
            if left() < ROOM_S:
                return want, None, _coverage(want, None, None, "too little time left")
            try:
                async with asyncio.timeout(min(_READ_S, left())):
                    doc = await read(want.target)
            except TimeoutError:
                return want, None, _coverage(want, None, None, "timeout")
            pay = await asyncio.to_thread(pay_from, want.target, doc)
            return want, pay, await asyncio.to_thread(_coverage, want, doc, pay)

    done = await asyncio.gather(*(one(w) for w in wants))
    pays = {want.key: pay for want, pay, _ in done if pay is not None}
    return pays, tuple(c for _, _, c in done)
