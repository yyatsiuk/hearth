"""Adaptive host limits. Immutable samples; one scheduler-owned state per hostname."""

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from statistics import median

# No Retry-After makes hearth wait longer than an hour: a larger value is a mistake or an
# attack on the caller's deadline, not a plan (audit 2026-12-19: 999999999 on a 429).
MAX_WAIT_S = 3600.0
_QUOTA_PREFIXES = ("x-ratelimit-", "ratelimit-", "x-rate-limit-")
# Leave a gap longer than the default single-read spacing plus jitter before a sibling can try.
_FIRST_ADDRESS_PAUSE_S = 2
_ADDRESS_PAUSE_LIMIT = 4096
# Four doublings from the 0.5 s start. A ten-page batch on one host at concurrency one
# then starts its last page at 72 s, inside the 120 s batch deadline; 16 s would leave
# pages unstarted. Longer waits are pauses (Retry-After, address backoff), not spacing.
_INTERVAL_CEILING_S = 8.0
# The same ten minutes an API endpoint cools down for when the server names no time.
QUIET_S = 600.0


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> float:
    """Seconds a `Retry-After` value asks for, at most `MAX_WAIT_S`; 0 when it asks for none."""
    if not value:
        return 0
    try:
        seconds = float(value)
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            seconds = (date - (now or datetime.now(UTC))).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0
    return min(seconds, MAX_WAIT_S) if math.isfinite(seconds) and seconds > 0 else 0


def _quota_spent(headers: Mapping[str, str]) -> bool:
    return any(
        name.lower().startswith(_QUOTA_PREFIXES)
        and name.lower().endswith("remaining")
        and value.strip() == "0"
        for name, value in headers.items()
    )


def asks_to_wait(
    http_status: int | None, retry_after: str | None, headers: Mapping[str, str] | None = None
) -> bool:
    """Whether a response is a rate limit: a 429, or a Retry-After that asks for a wait.

    RFC 9110 section 10.2.3 defines Retry-After on 503 and on redirects, RFC 6585 on 429;
    on a 2xx it asks for nothing. Reddit sends `retry-after: 0` on its ordinary 200 pages and
    on its 301 and 302 redirects (2026-12-19), so a redirect is a limit only when it names a
    positive wait. Any other error with the header stays a limit: GitHub's secondary rate
    limit answers 403 with Retry-After. The extension's owned-tab.js applies the same rule.

    Pass `headers` to also count a 403 or 503 whose quota headers say nothing remains
    (`X-RateLimit-Remaining: 0`). Those headers on a success only say the next request may be
    refused, so a 2xx never counts, whatever they say.
    """
    if http_status == 429:
        return True
    if http_status in {403, 503} and headers is not None and _quota_spent(headers):
        return True
    if retry_after is None or (http_status is not None and http_status < 300):
        return False
    if http_status is not None and http_status < 400:
        return retry_after_seconds(retry_after) > 0
    return True


@dataclass(frozen=True, slots=True)
class _State:
    concurrency: int = 2
    interval_s: float = 0.5
    samples: tuple[float, ...] = ()
    median_s: float | None = None
    hard_pause_until: float = 0
    backoff_until: float = 0
    generation: int = 0
    # Clock reading of the last failure signal; inf when it came without one.
    failed_at: float | None = None


@dataclass(frozen=True, slots=True)
class _AddressPause:
    until: float
    generation: int


class AdaptiveThrottle:
    def __init__(self, *, max_concurrency: int, min_interval_s: float) -> None:
        self.configure(max_concurrency=max_concurrency, min_interval_s=min_interval_s)
        self._states: dict[str, _State] = {}
        self._address_pauses: dict[str, dict[str, _AddressPause]] = {}
        self._address_count = 0
        self._next_address_expiry = math.inf

    def configure(self, *, max_concurrency: int, min_interval_s: float) -> None:
        self._ceiling, self._floor = max_concurrency, min_interval_s

    def limits(self, host: str, *, now: float | None = None) -> tuple[int, float]:
        """`now` is the clock `pause` uses; without it a slowed host is not forgiven."""
        state = self._settled(self._states.get(host, _State()), now)
        return min(self._ceiling, state.concurrency), max(self._floor, state.interval_s)

    @staticmethod
    def _settled(state: _State, now: float | None) -> _State:
        if now is None or state.failed_at is None:
            return state
        # Quiet means no failure signal and no pause in force: a Retry-After keeps it slowed.
        calm_since = max(state.failed_at, state.hard_pause_until, state.backoff_until)
        if now - calm_since < QUIET_S:
            return state
        start = _State()
        # Forget the trouble, not the speed the host has earned back since.
        return replace(
            state,
            concurrency=max(state.concurrency, start.concurrency),
            interval_s=min(state.interval_s, start.interval_s),
            samples=(),
            median_s=None,
            failed_at=None,
        )

    def pause(
        self, host: str, address: str, *, now: float, server_only: bool = False
    ) -> tuple[float, str | None]:
        self._expire_addresses(now)
        state = self._states.get(host, _State())
        host_ready = state.hard_pause_until
        if not server_only:
            host_ready = max(host_ready, state.backoff_until)
        entry = self._address_pauses.get(host, {}).get(address)
        if entry and entry.until >= host_ready:
            return entry.until, address
        return host_ready, None

    def _expire_addresses(self, now: float) -> None:
        # The common read pays only a clock comparison. Sweep all hosts once a deadline passes.
        if now < self._next_address_expiry:
            return
        self._address_count = 0
        self._next_address_expiry = math.inf
        for host, entries in list(self._address_pauses.items()):
            active = {url: entry for url, entry in entries.items() if entry.until > now}
            if active:
                self._address_pauses[host] = active
                self._address_count += len(active)
                first_expiry = min(entry.until for entry in active.values())
                self._next_address_expiry = min(self._next_address_expiry, first_expiry)
            else:
                del self._address_pauses[host]

    def cooldown(
        self,
        host: str,
        address: str,
        retry_after: str | None,
        *,
        http_status: int | None,
        now: float,
    ) -> bool:
        self._expire_addresses(now)
        # A 2xx asks for no wait whatever its Retry-After says (asks_to_wait), and clears the
        # backoff; the wait is at most MAX_WAIT_S.
        ok = http_status is not None and 200 <= http_status < 300
        seconds = retry_after_seconds(retry_after) if asks_to_wait(http_status, retry_after) else 0
        if not seconds:
            if ok:
                return self._reset_backoff(host, now)
            return False
        state = self._states.get(host, _State())
        until = now + seconds
        if http_status != 429 and self._remember_address(host, address, until, state.generation):
            resets = [
                entry.until
                for entry in self._address_pauses[host].values()
                if entry.generation == state.generation
            ]
            # Require progressively more evidence before imposing a long host pause.
            delay = _FIRST_ADDRESS_PAUSE_S * 2 ** (len(resets) - 1)
            ready = now + min(delay, max(resets) - now)
            self._states[host] = replace(state, backoff_until=max(state.backoff_until, ready))
        else:
            # At capacity, preserve a new address's wait by covering it with a hard host pause.
            self._states[host] = replace(state, hard_pause_until=max(state.hard_pause_until, until))
        return True

    def _remember_address(self, host: str, address: str, until: float, generation: int) -> bool:
        old = self._address_pauses.get(host, {}).get(address)
        if old:
            until = max(old.until, until)
        elif self._address_count >= _ADDRESS_PAUSE_LIMIT:
            return False
        else:
            self._address_count += 1
        self._address_pauses.setdefault(host, {})[address] = _AddressPause(until, generation)
        self._next_address_expiry = min(self._next_address_expiry, until)
        return True

    def _reset_backoff(self, host: str, now: float) -> bool:
        state = self._states.get(host)
        if state is None or not state.backoff_until:
            return False
        # Earlier addresses keep their deadlines and are excluded from the next backoff.
        self._states[host] = replace(state, backoff_until=0, generation=state.generation + 1)
        return state.backoff_until > now

    def observe(
        self,
        host: str,
        *,
        latency_s: float,
        status: str,
        http_status: int | None = None,
        now: float | None = None,
    ) -> None:
        state = self._settled(self._states.get(host, _State()), now)
        samples = (*state.samples, latency_s)
        # A stable 50-200 ms distribution must not back off on each slow sample
        # (crawl_bench); compare complete ten-response medians instead.
        spike = (
            len(samples) == 10
            and state.median_s is not None
            and median(samples) > state.median_s * 1.5
        )
        if status in {"blocked", "timeout"} or http_status in {429, 503} or spike:
            concurrency = min(self._ceiling, state.concurrency)
            interval = max(self._floor, state.interval_s)
            state = replace(
                state,
                concurrency=max(1, concurrency // 2),
                interval_s=min(max(self._floor, _INTERVAL_CEILING_S), interval * 2),
                samples=(),
                median_s=None,
                failed_at=math.inf if now is None else now,
            )
        elif status == "ok" and math.isfinite(latency_s) and latency_s >= 0:
            if len(samples) == 10:
                # Recover as the backoff grew: at most 50 successes from the ceiling to the floor.
                state = replace(
                    state,
                    concurrency=min(self._ceiling, state.concurrency + 1),
                    interval_s=max(self._floor, state.interval_s / 2),
                    samples=(),
                    median_s=median(samples),
                )
            else:
                state = replace(state, samples=samples)
        else:
            state = replace(state, samples=())
        self._states[host] = state
