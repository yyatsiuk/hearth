"""Adaptive host limits. Immutable samples; one scheduler-owned state per hostname."""

import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from statistics import median

# Leave a gap longer than the default single-read spacing plus jitter before a sibling can try.
_FIRST_ADDRESS_PAUSE_S = 2.0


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
    ready_at: float = 0


class AdaptiveThrottle:
    def __init__(self, *, max_concurrency: int, min_interval_s: float) -> None:
        self.configure(max_concurrency=max_concurrency, min_interval_s=min_interval_s)
        self._states: dict[str, _State] = {}
        self._address_pauses: dict[str, dict[str, float]] = {}

    def configure(self, *, max_concurrency: int, min_interval_s: float) -> None:
        self._ceiling, self._floor = max_concurrency, min_interval_s

    def limits(self, host: str) -> tuple[int, float]:
        state = self._states.get(host, _State())
        return min(self._ceiling, state.concurrency), max(self._floor, state.interval_s)

    def pause(self, host: str, address: str) -> tuple[float, str | None]:
        host_ready = self._states.get(host, _State()).ready_at
        address_ready = self._address_pauses.get(host, {}).get(address, 0)
        if address_ready and address_ready >= host_ready:
            return address_ready, address
        return host_ready, None

    def cooldown(
        self,
        host: str,
        address: str,
        retry_after: str | None,
        *,
        http_status: int | None,
        now: float,
    ) -> bool:
        seconds = retry_after_seconds(retry_after)
        if not seconds:
            return False
        until = now + seconds
        if http_status != 429:
            active = {
                url: end for url, end in self._address_pauses.get(host, {}).items() if end > now
            }
            active[address] = max(active.get(address, 0), until)
            self._address_pauses[host] = active
            # Two distinct addresses still asking to wait are evidence of a wider outage.
            until = (
                max(active.values())
                if len(active) > 1
                else now + min(seconds, _FIRST_ADDRESS_PAUSE_S)
            )
        state = self._states.get(host, _State())
        self._states[host] = replace(state, ready_at=max(state.ready_at, until))
        return True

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
            state = _State(max(1, concurrency // 2), interval * 2, ready_at=state.ready_at)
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
