"""Hosts that refused hearth's own plain request lately: their pages are rendered first.

docs/DESIGN.md section 5, HTTP first. A 401, 403 or 406, or a challenge, answering the plain
request for a page says the site wants a browser. For the adaptive scheduler's quiet period
(throttle.py, `QUIET_S`) the host's next pages skip the plain attempt: no request that is
certain to be refused, and an evidence call's render of such a page queues by rank at once
(host_order.py). Kept in memory, per daemon, like the scheduler's own state.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from hearth.engine.http_first.record import host_of
from hearth.policy.throttle import QUIET_S

# The plain readings' reasons (checks.plain_verdict) that say the site wants a browser.
# A rate limit is not one: the same plain request may be answered after it.
_REFUSALS = frozenset({"http_401", "http_403", "http_406", "challenge"})
# Bounds the memory; the oldest entries go first.
_LIMIT = 4096


def refusal(reason: str) -> bool:
    """Whether a plain reading's failure reason means the host wants a browser."""
    return reason in _REFUSALS


class PlainRefusals:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._until: dict[str, float] = {}

    def refused(self, url: str) -> None:
        """The host refused a plain request for `url` now."""
        self._until.pop(host := host_of(url), None)
        self._until[host] = self._clock() + QUIET_S
        while len(self._until) > _LIMIT:
            del self._until[next(iter(self._until))]

    def recent(self, url: str) -> bool:
        """Whether `url`'s host refused a plain request within the quiet period."""
        host = host_of(url)
        until = self._until.get(host)
        if until is None:
            return False
        if self._clock() >= until:
            del self._until[host]
            return False
        return True
