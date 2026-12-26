"""A response that is itself the refusal is read at once, not waited out.

docs/DESIGN.md section 5, Certain refusals. A Cloudflare challenge answered with HTTP 403
and `cf-mitigated: challenge` was waited out for 15 s before it counted as blocked, and it
did not clear on any read measured on 2026-11-26 (FlightAware, TickPick); a DataDome 403
spent the 2.5 s load grace. The page is captured as it is instead, and the detector's
verdict on that capture is the answer when it names the refusal; anything else is read
the ordinary way.
"""

import asyncio
from collections.abc import Mapping
from dataclasses import replace

from playwright.async_api import Error, Page, Response

from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser.navigation_check import PendingCheck
from hearth.engine.browser.page_script import run
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.snapshot.page import capture
from hearth.models import Document, ScrapeOptions

# A refusal page answers with one of these; a 200 page is never read at once.
REFUSAL_STATUSES = frozenset({401, 403, 429})
# The verdicts a capture taken at once may conclude: the response says it all, and waiting
# changes none of them (a rate limit asks to wait, a vendor's check stays a check).
CERTAIN_KINDS = frozenset(
    {"cloudflare_challenge", "datadome", "perimeterx", "akamai", "rate_limited", "http_429"}
)
# The vendors' markers detect.py looks for in a page's attributes (script and frame sources,
# ids, classes). At DOMContentLoaded the refusal page's own markup is already parsed.
_MARKERS = r"""() => {
    const signals = new RegExp([
        'captcha-delivery\\.com', 'datadome-captcha', 'px-captcha', 'px-block', 'perimeterx',
        'errors\\.edgesuite\\.net', 'akamai-error', 'akamai-reference',
    ].join('|'), 'i');
    for (const element of document.querySelectorAll('*')) {
        for (const attribute of element.attributes) {
            if (signals.test(attribute.value)) return true;
        }
    }
    return false;
}"""


def refusal_headers(status: int, headers: Mapping[str, str]) -> bool:
    """Whether the status and headers alone say the response is the refusal."""
    if status not in REFUSAL_STATUSES:
        return False
    # 401 is a login wall and 429 a rate limit whatever the body says (detect.py).
    return (
        status in {401, 429}
        or headers.get("cf-mitigated", "").lower() == "challenge"
        or "x-datadome" in headers
    )


def certain(document: Document) -> bool:
    """Whether a document read without settling is the refusal itself."""
    if document.status == "login_wall":
        return document.http_status == 401
    return (
        document.status == "blocked"
        and document.block is not None
        and document.block.kind in CERTAIN_KINDS
    )


async def shows_refusal(page: Page, response: tuple[int, Mapping[str, str]] | None) -> bool:
    """Whether the main document looks like a refusal: its headers, or a vendor's markup."""
    if response is None or response[0] not in REFUSAL_STATUSES:
        return False
    if refusal_headers(*response):
        return True
    try:
        return bool(await run(page, _MARKERS))
    except Error:
        return False  # the document changed under the check; the ordinary read decides


async def read_at_once(
    page: Page,
    reader: BrowserFetch,
    url: str,
    response: Response | None,
    options: ScrapeOptions,
) -> PendingCheck | None:
    """The refusal captured as it stands, or None to read the page the ordinary way."""
    if reader.failure or not await shows_refusal(page, reader.response):
        return None
    try:
        snapshot = await capture(page, url, response)
    except Error:
        return None  # navigated (a check that reloads); the ordinary read follows it
    if reader.response is not None:
        status, headers = reader.response
        snapshot = await asyncio.to_thread(replace, snapshot, http_status=status, headers=headers)
    document = await asyncio.to_thread(from_snapshot, snapshot, options)
    return PendingCheck(document, snapshot) if certain(document) else None
