"""The `unlock` tool: an agent hands a site's check to the person and gets the page back.

hearth never clicks, types or solves anything: the window is the ordinary Chrome of
`hearth unlock`, the person passes the check there, and the pass it leaves is checked by the
ordinary reader (docs/DESIGN.md section 5, Unlock and passes).
"""

import asyncio
import json

from hearth.daemon.tool_support import ToolCall, current
from hearth.engine.browser.passes import site_of
from hearth.engine.detect.checks import archived_check, passable
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document, render_header
from hearth.reading.continuation import paginating
from hearth.text.links import clean_url
from hearth.text.urls import with_https
from hearth.tools import tool
from hearth.tools.caller import replying
from hearth.tools.reply import Reply
from hearth.tools.requests import ScrapeRequest
from hearth.unlock.agent import Finished, Job, Unlocks
from hearth.unlock.session import is_copy, minutes, not_passable, pass_line, refusal

# The client waits 130 s for a reply (daemon/batch_protocol.py); a call ends inside that.
CALL_S = 110.0
# Room kept for the read after the window: the reader's 30 s default and its queue.
READ_RESERVE_S = 35.0
# The page as a batch shows one; once the pass is stored every read of the site works.
PAGE_CHARS = 8_000
# The ordinary reader alone, fresh, as `hearth unlock` reads (unlock/cli.py): a recovered
# or paid read would hide whether there is a check and whether the pass works.
_OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, browser_http=False)


@tool(
    description=(
        "For a page whose blocked reply names this tool: opens it in an ordinary Chrome window "
        "and alerts the user to pass the check there; hearth never clicks or solves it. Returns "
        "the page once passed, or says the window is still waiting: call again with the same url."
    ),
)
async def unlock(url: str) -> Reply:
    call = current.get()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CALL_S
    target = clean_url(with_https(url))
    if not target or not target.startswith(("http://", "https://")):
        return _said("unlock needs an http(s) URL.")
    unlocks: Unlocks = call.reads.service.unlocks
    if refused := await refusal(target, unlocks.gate):
        return _said(refused)
    site = site_of(target)
    job = unlocks.current(site)
    if job is None:
        opened = await _open(call, unlocks, target, site)
        if isinstance(opened, Reply):
            return opened
        job = opened
    finished = await unlocks.wait(job, deadline - loop.time() - READ_RESERVE_S)
    if finished is None:
        return _said(_waiting(job, target, unlocks.clock()))
    unlocks.collected(job)
    return await _after(call, unlocks, job, target, finished)


async def _open(call: ToolCall, unlocks: Unlocks, url: str, site: str) -> Job | Reply:
    if other := unlocks.other(site):
        return _said(
            f"Refused: the unlock window for {other.site} is still open; the user passes one "
            f"check at a time. Call unlock(url={json.dumps(other.url)}) to wait for it."
        )
    first = await _read(call, url)
    if first.ok and not is_copy(first):
        return await _page(
            call, url, first, "The page reads without a check now; nothing to unlock."
        )
    if reason := not_passable(first) or _no_check(first):
        return _said(f"{reason}\n{render_header(first)}")
    started = await unlocks.start(url, site)
    return _said(started) if isinstance(started, str) else started


def _no_check(document: Document) -> str | None:
    # Only a check hearth detected opens a window for the agent; `hearth unlock` stays the
    # person's own choice for a page hearth misjudged.
    if passable(document) or archived_check(document):
        return None
    return f"Nothing to unlock: hearth found no check a person can pass ({_state(document)})."


async def _after(call: ToolCall, unlocks: Unlocks, job: Job, url: str, finished: Finished) -> Reply:
    site, made = finished.site, finished.made
    if finished.error:
        return _said(f"The unlock window for {site} failed: {finished.error}.")
    if made is None:
        return _said(_nothing_kept(job, finished))
    document = await _read(call, url)
    kept = await asyncio.to_thread(unlocks.store.for_host, site)
    # The reader removes a pass that meets the check again (engine/browser/pass_use.py).
    if not any(item.created == made.created for item in kept):
        return _said(
            f"The check the user passed for {site} did not carry over to hearth's reader, "
            f"so the pass was removed.\nStatus: {_state(document)}\nNext step: do not call "
            "unlock again for this site; ask the user to open the page in their own browser."
        )
    if document.ok and not is_copy(document):
        lead = f"The user passed the check. {pass_line(made)} Later reads of this site carry it."
        return await _page(call, url, document, lead)
    return _said(f"{pass_line(made)}\n{render_header(document)}")


def _nothing_kept(job: Job, finished: Finished) -> str:
    site = finished.site
    if finished.outcome == "closed":
        ended = f"The window was closed before {site} set a cookie"
    elif finished.outcome == "timeout":
        ended = f"Nobody passed the check on {site} within {minutes(job.timeout_s)}"
    else:
        ended = f"The window left no cookie for {site}"
    return (
        f"{ended}; nothing was stored.\nNext step: report that the page needs the user to "
        "pass a check; call unlock again only if the user asks for another try."
    )


def _waiting(job: Job, url: str, now: float) -> str:
    elapsed = now - job.started
    asked = "a notification asked the user" if job.notified else "the user can pass it there"
    return (
        f"An ordinary Chrome window is open on {job.site} for its check; {asked}. hearth "
        f"does not control the window. Open {_span(elapsed)}; it closes in "
        f"{_span(job.timeout_s - elapsed)} if nobody passes.\n"
        f"Next step: call unlock(url={json.dumps(url)}) again to keep waiting; it returns the "
        "page once the user has passed the check. Do not read the page before that."
    )


def _span(seconds: float) -> str:
    seconds = max(seconds, 0.0)
    return f"{round(seconds)} s" if seconds < 90 else minutes(seconds)


def _state(document: Document) -> str:
    kind = document.block.kind if document.block else None
    return f"{document.status} ({kind})" if kind else document.status


async def _read(call: ToolCall, url: str) -> Document:
    request = ScrapeRequest(cwd=call.body.cwd, source=call.body.source, url=url, options=_OPTIONS)
    return await call.scrape(request)


async def _page(call: ToolCall, url: str, document: Document, lead: str) -> Reply:
    # The page is shown as a scrape shows it, and its paging hints name a plain scrape,
    # which now carries the pass: unlock itself takes no offset.
    with replying(call.body.source, "scrape", call.body.tool_set), paginating(url, ScrapeOptions()):
        text = await asyncio.to_thread(render_document, document, PAGE_CHARS)
    return Reply(text=f"{lead}\n{text}")


def _said(text: str) -> Reply:
    return Reply(text=text, failed=True)
