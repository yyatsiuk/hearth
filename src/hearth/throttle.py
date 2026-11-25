"""Adaptive host limits. Immutable samples; one scheduler-owned state per hostname."""

import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from statistics import median

# Leave a gap longer than the default single-read spacing plus jitter before a sibling can try.
_FIRST_ADDRESS_PAUSE_S = 2
_ADDRESS_PAUSE_LIMIT = 4096


def retry_after_seconds(value: str | None, *, now: datetime | None = None) -> float:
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
    return seconds if math.isfinite(seconds) and seconds > 0 else 0


@dataclass(frozen=True, slots=True)
class _State:
    concurrency: int = 2
    interval_s: float = 0.5
    samples: tuple[float, ...] = ()
    median_s: float | None = None
    hard_pause_until: float = 0
    backoff_until: float = 0
    generation: int = 0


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

    def limits(self, host: str) -> tuple[int, float]:
        state = self._states.get(host, _State())
        return min(self._ceiling, state.concurrency), max(self._floor, state.interval_s)

    def pause(self, host: str, address: str, *, now: float) -> tuple[float, str | None]:
        self._expire_addresses(now)
        state = self._states.get(host, _State())
        host_ready = max(state.hard_pause_until, state.backoff_until)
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
        seconds = retry_after_seconds(retry_after)
        if not seconds:
            if http_status is not None and 200 <= http_status < 300:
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
    ) -> None:
        state = self._states.get(host, _State())
        samples = (*state.samples, latency_s)
        # A stable 50-200 ms distribution must not back off on each slow sample
        # (crawl_bench); compare complete ten-response medians instead.
        spike = (
            len(samples) == 10
            and state.median_s is not None
            and median(samples) > state.median_s * 1.5
        )
        if status in {"blocked", "timeout"} or http_status in {429, 503} or spike:
            concurrency, interval = self.limits(host)
            state = replace(
                state,
                concurrency=max(1, concurrency // 2),
                interval_s=interval * 2,
                samples=(),
                median_s=None,
            )
        elif status == "ok" and math.isfinite(latency_s) and latency_s >= 0:
            if len(samples) == 10:
                state = replace(
                    state,
                    concurrency=min(self._ceiling, state.concurrency + 1),
                    interval_s=max(self._floor, state.interval_s - 0.125),
                    samples=(),
                    median_s=median(samples),
                )
            else:
                state = replace(state, samples=samples)
        else:
            state = replace(state, samples=())
        self._states[host] = state
