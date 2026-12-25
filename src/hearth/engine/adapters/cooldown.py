"""Per-host cool-down for adapter endpoints that said they are out of quota or not answering.

Measured 2026-11-17 while reading several thousand pages: once the anonymous Stack Exchange
quota (300 a day) was used up, every Stack Overflow page spent most of its deadline on the
API before the browser could read it, and 56 pages in 15 minutes ended in a timeout. GitHub
refused each issue page's API request with 403 and ``x-ratelimit-remaining: 0``. Remembering
the refusal per endpoint host lets later pages go straight to the page tiers.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from hearth.engine.direct.client import RawResource
from hearth.policy.throttle import MAX_WAIT_S
from hearth.reading.request_budget import current_budget

log = logging.getLogger(__name__)

DEFAULT_S = 600.0
MAX_S = MAX_WAIT_S
# One slow answer must not switch an API off; three in a row with no answer between them
# means the endpoint, not one request, is the problem.
TIMEOUTS_TO_COOL = 3
_AVAILABLE_IN = re.compile(r"available in (\d+) seconds")


@dataclass(frozen=True, slots=True)
class _Cooling:
    until: float
    failure: RawResource | Exception


def endpoint_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


class EndpointCooldown:
    """Remembers, per endpoint host, a quota or availability failure until it expires."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self._clock, self._wall = clock, wall
        self._cooling: dict[str, _Cooling] = {}
        self._timeouts: dict[str, int] = {}
        self._research_locks: dict[str, asyncio.Lock] = {}
        self._research_next: dict[str, float] = {}
        self._alerts = asyncio.Lock()
        self._next_alert_poll = 0.0

    @asynccontextmanager
    async def paced_endpoint(self, url: str) -> AsyncIterator[None]:
        # These limits apply to the API paths. Metadata lookups do not download patent XML.
        parts = urlsplit(url)
        if parts.netloc == "export.arxiv.org" and parts.path == "/api/query":
            delay = 3.0
        elif parts.netloc == "data.epo.org" and parts.path.startswith("/publication-server/rest/"):
            delay = 9.0
        elif parts.netloc == "web.archive.org" and parts.path == "/cdx/search/cdx":
            # Of nine questions, three at a time, six got HTTP 429; of 99 one by one, a second
            # apart, none (2026-12-25). The copies are read from the same host.
            delay = 1.0
        else:
            yield
            return
        host = parts.netloc
        budget = current_budget.get()
        async with AsyncExitStack() as stack:
            with (
                budget.timing.host.measure() if budget else nullcontext(),
                budget.queued() if budget else nullcontext(),
            ):
                await stack.enter_async_context(
                    self._research_locks.setdefault(host, asyncio.Lock())
                )
                if (wait := self._research_next.get(host, 0.0) - self._clock()) > 0:
                    await asyncio.sleep(wait)
            try:
                yield
            finally:
                self._research_next[host] = self._clock() + delay

    @asynccontextmanager
    async def nws_alert_poll(self, deadline: float) -> AsyncIterator[bool]:
        """NWS recommends 30 seconds between CAP polls, including different alert filters."""
        if self._alerts.locked() or self._next_alert_poll >= deadline:
            yield False
            return
        async with self._alerts:
            if (wait := self._next_alert_poll - self._clock()) > 0:
                await asyncio.sleep(wait)
            try:
                yield True
            finally:
                # Count from completion so admission delays cannot bunch dispatches together.
                self._next_alert_poll = self._clock() + 30.0

    def remembered(self, host: str) -> RawResource | Exception | None:
        """The failure to repeat for ``host`` while it cools down, else None."""
        entry = self._cooling.get(host)
        if entry is None:
            return None
        if self._clock() >= entry.until:
            self._cooling = {k: v for k, v in self._cooling.items() if k != host}
            return None
        return entry.failure

    def answered(self, resource: RawResource) -> None:
        """Record an endpoint response; a quota or rate-limit answer starts a cool-down."""
        host = endpoint_host(resource.url)
        self._timeouts = {k: v for k, v in self._timeouts.items() if k != host}
        seconds = self._limited_for(resource)
        if seconds is not None:
            self._start(host, seconds, resource)

    def limited(self, resource: RawResource) -> bool:
        """Whether this answer says the endpoint's quota or rate limit is used up."""
        return self._limited_for(resource) is not None

    def exhausted(self, host: str, error: Exception, hint_s: float | None = None) -> Exception:
        """Record an adapter's own quota-exhausted error and return it for raising."""
        self._start(host, hint_s if hint_s else None, error)
        return error

    def timed_out(self, host: str, error: Exception) -> None:
        count = self._timeouts.get(host, 0) + 1
        self._timeouts = {**self._timeouts, host: count}
        if count >= TIMEOUTS_TO_COOL:
            self._timeouts = {k: v for k, v in self._timeouts.items() if k != host}
            self._start(host, None, error)

    def _start(self, host: str, hint_s: float | None, failure: RawResource | Exception) -> None:
        seconds = DEFAULT_S if hint_s is None else min(MAX_S, max(1.0, hint_s))
        log.info("Adapter endpoint %s cools down for %d s", host, seconds)
        self._cooling = {**self._cooling, host: _Cooling(self._clock() + seconds, failure)}

    def _limited_for(self, resource: RawResource) -> float | None:
        """Seconds the server asked for (None for our default), or None when not limited."""
        headers = {key.lower(): value for key, value in resource.headers.items()}
        if resource.status == 429 or (
            resource.status == 403
            and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers)
        ):
            # A hint of 0 means "retry now"; only a missing hint falls back to ten minutes.
            hint = self._hint(headers)
            return DEFAULT_S if hint is None else hint
        if resource.status == 400:
            return _throttle_hint(resource.body)
        return None

    def _hint(self, headers: Mapping[str, str]) -> float | None:
        retry_after = (headers.get("retry-after") or "").strip()
        if retry_after.isdigit():
            return float(retry_after)
        if retry_after:
            try:
                return parsedate_to_datetime(retry_after).timestamp() - self._wall()
            except (TypeError, ValueError):
                log.info("Unreadable retry-after header ignored")
        reset = (headers.get("x-ratelimit-reset") or "").strip()
        if reset.isdigit() and headers.get("x-ratelimit-remaining") == "0":
            return float(reset) - self._wall()
        return None


def _throttle_hint(body: bytes) -> float | None:
    """Stack Exchange answers HTTP 400 with ``error_name: throttle_violation`` when throttled."""
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("error_name") != "throttle_violation":
        return None
    match = _AVAILABLE_IN.search(str(payload.get("error_message", "")))
    return float(match[1]) if match else DEFAULT_S
