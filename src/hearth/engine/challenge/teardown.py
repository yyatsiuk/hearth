"""Closing a recovery attempt inside the read's budget (docs/DESIGN.md section 5, One budget).

On 2026-11-26 a FlightAware recovery had read the page (305 words) 10.9 s into the read and
then spent the rest of the 30 s deadline closing its Chrome, so the reading was lost and the
read timed out. Which step waited was not established: the same close took 0.1-0.4 s on
TickPick, wikidocs and Yelp the same day. The attempt's resources now get the caller's
cleanup reserve; a close that takes longer goes on in the background, never cancelled, so
the Chrome process and its profile are still cleaned up, and the reading is returned.
"""

import asyncio
import logging
from contextlib import AsyncExitStack

from hearth.egress.browser_errors import browser_error_label

log = logging.getLogger(__name__)
# Kept back from the read's deadline for closing the recovery Chrome; a kept profile also
# needs Chrome's graceful cookie flush. Measured closes took 0.1-0.4 s.
FRESH_RESERVE_S = 2.0
KEPT_RESERVE_S = 12.0
# Closes still running after their reserve; kept referenced until they end.
_closing: set[asyncio.Task[None]] = set()


async def close_within(resources: AsyncExitStack, seconds: float) -> None:
    """Close the attempt's resources; after `seconds` the close goes on in the background."""
    closing = asyncio.ensure_future(resources.aclose())
    try:
        done, _ = await asyncio.wait({closing}, timeout=seconds)
    except asyncio.CancelledError:
        _keep(closing)
        raise
    if closing in done:
        closing.result()
        return
    log.warning({"operation": "diagnostic", "event": "recovery_close_late", "seconds": seconds})
    _keep(closing)


def _keep(closing: asyncio.Task[None]) -> None:
    _closing.add(closing)
    closing.add_done_callback(_finished)


def _finished(closing: asyncio.Task[None]) -> None:
    _closing.discard(closing)
    if not closing.cancelled() and (error := closing.exception()) is not None:
        label = browser_error_label(error)
        log.warning(
            {
                "operation": "diagnostic",
                "event": "recovery_close_failed",
                "cause": label,
            }
        )
