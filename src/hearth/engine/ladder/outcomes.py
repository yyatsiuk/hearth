"""Build the documents returned to callers and retained during batch recovery."""

from __future__ import annotations

import time
from datetime import UTC, datetime

from hearth.egress.context import RouteTrace, current_trace
from hearth.egress.errors import OriginRefused, network_kind
from hearth.engine.detect.checks import with_unlock_hint
from hearth.engine.detect.verdict import REFUSAL_STEPS
from hearth.engine.ladder.unresolved import unresolved_step
from hearth.engine.table.read import size_failure, table_failure
from hearth.models import BlockInfo, Diagnostics, Document
from hearth.policy.gate import PRIVATE_ADDRESS_GUIDANCE
from hearth.reading.timing import ReadTiming, timeout_step, timing_scope


def stamped(trace: RouteTrace, document: Document, started: float) -> Document:
    stamped = trace.stamp(document)
    # A connected reading went through the person's Chrome; the public reader's routes
    # stay listed beside it.
    egress = (
        "connected_browser" if document.tier == "connected_browser" else stamped.diagnostics.egress
    )
    return stamped.model_copy(
        update={
            "diagnostics": stamped.diagnostics.model_copy(
                update={"egress": egress, "total_ms": int((time.monotonic() - started) * 1000)}
            )
        }
    )


def retain_batch_refusal(
    document: Document, url: str, retry_on_block: bool, unlock_available: bool
) -> None:
    """The timing callback can replace the retained document and shorten the batch deadline."""
    timing = timing_scope.get()
    if document.status == "blocked" and timing and timing.retain_refusal:
        if trace := current_trace.get():
            document = trace.stamp(document)
        timing.retain_refusal(hint(document, url, retry_on_block, unlock_available))


def hint(document: Document, url: str, retry_on_block: bool, unlock_available: bool) -> Document:
    # Added at read time, never cached: host policy can forbid unlock after a block.
    if not retry_on_block or not unlock_available:
        return document
    return with_unlock_hint(document, url)


def refused(url: str, error: OriginRefused, elapsed_ms: int = 0) -> Document:
    return Document(
        url=url,
        final_url=url,
        status="blocked",
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(total_ms=elapsed_ms),
        block=BlockInfo(
            kind=error.kind,
            evidence=str(error),
            suggestion=(
                # Chrome had already tried twice; it is remembered (recent_failures.py).
                "The site reset the connection on each try; use another source. An "
                "immediate retry answers from memory for two minutes; fresh=true asks again."
                if error.kind == "connection_reset"
                else "Try the original URL again later."
            ),
        ),
    )


def error(
    url: str,
    error: str,
    *,
    elapsed_ms: int = 0,
    timing: ReadTiming | None = None,
    refused: bool = False,
    single: bool = False,
) -> Document:
    failure = table_failure(url, error) or size_failure(error)
    kind = failure.kind if failure else network_kind(error)
    if single and kind == "timeout" and timing and (queued := timing.queue_timeout()):
        failure = queued
        error = queued.evidence
    if refused and kind == "network":
        kind = "policy_refused"
    return Document(
        url=url,
        final_url=url,
        status="error",
        error=error,
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(total_ms=elapsed_ms),
        block=failure
        or BlockInfo(
            kind=kind,
            evidence=error,
            suggestion=PRIVATE_ADDRESS_GUIDANCE
            if kind == "private_address"
            else (
                timeout_step(timing, remembered=bool(timing and timing.site.started))
                if kind == "timeout"
                else unresolved_step(url)
                if kind == "dns"
                else REFUSAL_STEPS.get(kind, "Check the URL and network connection.")
            ),
        ),
    )
