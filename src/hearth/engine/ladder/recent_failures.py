"""A timeout or a reset is remembered per address for two minutes: do not pay twice.

docs/DESIGN.md section 5, Two-minute memory. An agent whose read timed out reads the same
address again at once, and pays the whole deadline again: on 2026-11-26 one question took
hearth 185.5 s, a FlightAware read, its retry with a longer limit, then a batch with it. A
second read of the address within two minutes answers at once with the first outcome and
its age, unless the caller passes `fresh` or gives the read more time than the first had.
Kept in memory, per daemon, like the remembered checks (engine/ladder/recent_checks.py);
the cache keeps blocks and gone pages for their own times.
"""

import time
from collections import OrderedDict
from dataclasses import dataclass

from hearth.cache.store import deadline_limited_block
from hearth.models import Document, ScrapeOptions
from hearth.reading.timing import ReadTiming

TTL_S = 120.0
_MAX_ADDRESSES = 512
# What is remembered: a read that ran out of time after it reached the site, and a site that
# reset the connection (Chrome had already tried twice; docs/DESIGN.md section 5).
KINDS = frozenset({"timeout", "connection_reset"})
# Marks a remembered failure in the reply (document_output.py).
REMEMBERED = "recent_failure"


@dataclass(frozen=True, slots=True)
class _Failure:
    document: Document
    when: float
    # The time the failed read had; a read given more is asked again.
    allowed_s: float
    at_page_limit: bool


class RecentFailures:
    def __init__(self, ttl_s: float = TTL_S) -> None:
        self._ttl_s = ttl_s
        self._failures: OrderedDict[tuple[str, str | None, str], _Failure] = OrderedDict()

    def remember(
        self,
        url: str,
        document: Document,
        options: ScrapeOptions,
        partition: str = "",
        *,
        at_page_limit: bool = False,
    ) -> None:
        """Keep a timeout or reset for this address, selector and egress partition."""
        if document.cached or document.meta.get(REMEMBERED):
            return
        key = (url, options.wait_for, partition)
        if (
            document.block is None
            or document.block.kind not in KINDS
            or document.ok
            or deadline_limited_block(document)
        ):
            self._failures.pop(key, None)
            return
        self._failures[key] = _Failure(document, _now(), options.budget_s, at_page_limit)
        self._failures.move_to_end(key)
        while len(self._failures) > _MAX_ADDRESSES:
            self._failures.popitem(last=False)

    def answer(
        self,
        url: str,
        options: ScrapeOptions,
        partition: str = "",
        *,
        timing: ReadTiming | None = None,
    ) -> Document | None:
        """The remembered outcome of `url`, or None to read it."""
        key = (url, options.wait_for, partition)
        failure = self._failures.get(key)
        if failure is None:
            return None
        if _now() - failure.when >= self._ttl_s:
            del self._failures[key]
            return None
        if options.fresh or options.budget_s > failure.allowed_s:
            return None
        if timing is not None:
            timing.remembered_page_limit = failure.at_page_limit
        document = failure.document
        return document.model_copy(
            update={"cached": True, "meta": {**document.meta, REMEMBERED: "true"}}
        )


def _now() -> float:
    return time.monotonic()
