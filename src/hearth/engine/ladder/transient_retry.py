"""One bounded second read after a gateway error.

A site's front proxy answers 502 or 504 while its application restarts or a backend is slow,
and the next request, seconds later, works (a law-text site answered one read with 502 and
the following read, minutes later, with the page). hearth made no second attempt on any tier,
so the agent was told the page was down. A 502 or 504 on a page someone asked for is read
once more, after a short wait, inside the time that read has left and the host's own pacing.
A 503 is not retried: with Retry-After it is the site's request to slow down, which the host
pause keeps (policy/throttle.py), and without it the site has said nothing about when.
What the server asked for is the pause the throttle recorded from the response's header
(`cooldown`, by `retry_after_seconds` and `asks_to_wait`), not a second reading of the header.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from urllib.parse import urlsplit

from hearth.egress.browser_errors import browser_error_label
from hearth.engine.result import ScrapeResult
from hearth.models import Document
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import current_budget, request_deadline
from hearth.request_context import current_job, glancing, standing_in

log = logging.getLogger(__name__)

# A proxy that is restarting its backend answers again within seconds; a longer wait costs the
# agent more than it recovers.
GATEWAY_ERRORS = frozenset({502, 504})
BASE_WAIT_S = 2.0
# The longest a Retry-After is waited out. Past it the read reports the failure now.
MAX_WAIT_S = 10.0
# What a second read needs to finish: a plain request is quick, a Chrome read is not.
MIN_READ_S = 6.0
# Left for the caller's own reply after a second read that ran to the deadline.
RESERVE_S = 1.0


async def pause(seconds: float) -> None:
    await asyncio.sleep(seconds)


def gateway_error(document: Document) -> bool:
    return (
        document.status == "error"
        and document.http_status in GATEWAY_ERRORS
        and document.block is not None
        and document.block.kind == "http_error"
    )


def _asked_for() -> bool:
    # A crawl would double its load on a host that is failing, an eval is a benchmark, and a
    # glance or an evidence call's page exists to be quick.
    return (
        current_job.get() in {"scrape", "batch"}
        and not glancing.get()
        and standing_in.get() is None
    )


def _limit(deadline: float) -> float:
    budget = current_budget.get()
    end = request_deadline(deadline)
    return min(end, budget.host_deadline) if budget is not None else end


def _wait(gate: Gatekeeper, url: str) -> float:
    """Seconds before the second read: a short wait, or what the server asked for."""
    stated = gate.pause_remaining(url) if isinstance(gate, PolicyGate) else 0.0
    return max(BASE_WAIT_S, stated)


async def after_gateway_error(
    first: ScrapeResult,
    url: str,
    deadline: float,
    gate: Gatekeeper,
    read: Callable[[], Awaitable[ScrapeResult]],
) -> ScrapeResult:
    """`first`, or the answer of one more `read` when `first` is a gateway error that fits."""
    if not gateway_error(first.document) or not _asked_for():
        return first
    wait = _wait(gate, url)
    loop = asyncio.get_running_loop()
    # The wait and a second read must both fit in what this read has left; otherwise the
    # agent gets the failure now, with the time to act on it.
    if wait > MAX_WAIT_S or loop.time() + wait + MIN_READ_S > _limit(deadline):
        return first
    await pause(wait)
    try:
        async with asyncio.timeout_at(_limit(deadline) - RESERVE_S):
            again = await read()
    except Exception as exc:
        # Whatever stopped the second read, the first answer is still the one the site gave.
        _log(url, first.document, "failed", browser_error_label(exc))
        return replace(first, document=_noted(first.document, wait, None))
    if again.document.ok:
        _log(url, first.document, "answered")
        attempts = first.document.diagnostics.attempts + again.document.diagnostics.attempts
        diagnostics = again.document.diagnostics.model_copy(update={"attempts": attempts})
        return replace(
            again, document=again.document.model_copy(update={"diagnostics": diagnostics})
        )
    _log(url, first.document, "still_failing")
    return replace(first, document=_noted(first.document, wait, again.document))


def _log(url: str, first: Document, outcome: str, cause: str | None = None) -> None:
    log.info(
        {
            "operation": "diagnostic",
            "event": "gateway_retry",
            "host": urlsplit(url).hostname,
            "http_status": first.http_status,
            "outcome": outcome,
            "cause": cause,
        }
    )


def _noted(first: Document, wait: float, second: Document | None) -> Document:
    """The first failure, saying a second read was made so no one repeats it at once."""
    assert first.block is not None
    seen = second.block.evidence if second is not None and second.block else None
    if seen is None:
        tail = f"a second read {wait:g} s later did not finish"
    elif seen == first.block.evidence:
        tail = f"the same on a second read {wait:g} s later"
    else:
        tail = f"a second read {wait:g} s later also failed ({seen})"
    attempts = first.diagnostics.attempts + (second.diagnostics.attempts if second else 1)
    block = first.block.model_copy(update={"evidence": f"{first.block.evidence}; {tail}"})
    diagnostics = first.diagnostics.model_copy(update={"attempts": attempts})
    return first.model_copy(update={"block": block, "diagnostics": diagnostics})
