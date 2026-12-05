"""A page its own scripts turned into an error screen, read as the server sent it.

Measured 2026-11-19 on Medium (`article-medium-airbnb`): one read in six showed Medium's
"500 Apologies, but something went wrong on our end" screen (32 words, title "Medium")
although the document had answered HTTP 200 (a Cloudflare cache hit) and the inline
`window.__APOLLO_STATE__` script the server sends with it still held the whole article
(73,398 characters); the same URL over plain HTTP read 3,320 words each of the three times
it was asked. What the page's scripts did between the response and the screen is not
visible to the reader; the response held the page.

So when the rendered page is an error screen (`detect`: an `error` page by its own words,
served with a 2xx status), the main document's response, which Chrome already has, is
read without a browser (`http_first.extract`), under HTTP first's checks: an HTML 200
answer with no refresh, rate-limit or challenge marker, and an `ok` reading of 50 words or
more. Then it is the reply, labelled. A site that is really down serves its error in the
response too, which fails the checks, and the error stands. Nothing is asked again.
"""

from __future__ import annotations

import asyncio
import logging

from playwright.async_api import Error, Response

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.direct.client import RawResource
from hearth.engine.http_first.checks import document_verdict, plain_verdict
from hearth.engine.http_first.client import HTML_CAP
from hearth.engine.http_first.extract import read_plain
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Document, ScrapeOptions

log = logging.getLogger(__name__)

SOURCE = "served_html"
WARNING = "script_error_screen"


def error_screen(document: Document) -> bool:
    """Whether a rendered page is only an error message although it answered 2xx."""
    return (
        document.status == "error"
        and document.block is not None
        and document.block.kind == "error_page"
        and document.http_status is not None
        and 200 <= document.http_status < 300
    )


def served_reading(rendered: Document, raw: RawResource, options: ScrapeOptions) -> Document | None:
    """The response's reading when `rendered` is an error screen and the response holds the
    page; None keeps the rendered result."""
    if not error_screen(rendered) or plain_verdict(raw) is not None:
        return None
    try:
        served = read_plain(raw, options)
    except (ValueError, RecursionError):
        return None
    if document_verdict(served) is not None:
        return None
    evidence = rendered.block.evidence if rendered.block else ""
    screen = evidence[:1].lower() + evidence[1:]
    return served.model_copy(
        update={
            "url": rendered.url,
            "tier": rendered.tier,
            "meta": {**served.meta, "html_source": SOURCE, "error_screen": screen},
            "diagnostics": rendered.diagnostics.model_copy(
                update={
                    "main_confidence": served.diagnostics.main_confidence,
                    "removed_blocks": served.diagnostics.removed_blocks,
                    "warnings": (*served.diagnostics.warnings, WARNING),
                }
            ),
        }
    )


async def read_served(
    response: Response,
    snapshot: PageSnapshot,
    rendered: Document,
    options: ScrapeOptions,
    seconds: float,
) -> tuple[Document, RawResource] | None:
    """The main document's response read without a browser, when `rendered` is an error
    screen and the response holds the page; the response's bytes come from Chrome, which
    already has them, within `seconds`."""
    if not error_screen(rendered) or seconds <= 0:
        return None
    try:
        body = await asyncio.wait_for(response.body(), timeout=seconds)
    except (Error, TimeoutError) as error:
        label = browser_error_label(error)
        log.info("Main document body unavailable after an error screen (%s)", label)
        return None
    if len(body) > HTML_CAP:
        return None
    raw = RawResource(
        url=snapshot.url,
        final_url=snapshot.final_url,
        status=snapshot.http_status or 0,
        headers=dict(snapshot.headers),
        body=body,
        fetched_at=snapshot.captured_at,
    )
    served = await asyncio.to_thread(served_reading, rendered, raw, options)
    return (served, raw) if served is not None else None
