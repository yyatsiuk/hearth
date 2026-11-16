"""Adaptive host limits. Immutable samples; one scheduler-owned state per hostname."""

import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from statistics import median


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

    def configure(self, *, max_concurrency: int, min_interval_s: float) -> None:
        self._ceiling, self._floor = max_concurrency, min_interval_s

    def limits(self, host: str) -> tuple[int, float]:
        state = self._states.get(host, _State())
        return min(self._ceiling, state.concurrency), max(self._floor, state.interval_s)

    def ready_at(self, host: str) -> float:
        return self._states.get(host, _State()).ready_at

    def cooldown(self, host: str, retry_after: str | None, *, now: float) -> None:
        state = self._states.get(host, _State())
        self._states[host] = replace(
            state, ready_at=max(state.ready_at, now + retry_after_seconds(retry_after))
        )

    def observe(
        self,
        host: str,
        *,
        latency_s: float,
        status: str,
        now: float,
        http_status: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        state = self._states.get(host, _State())
        cooldown = max(state.ready_at, now + retry_after_seconds(retry_after))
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
            state = _State(max(1, concurrency // 2), interval * 2, ready_at=cooldown)
        elif status == "ok" and math.isfinite(latency_s) and latency_s >= 0:
            if len(samples) == 10:
                state = replace(
                    state,
                    concurrency=min(self._ceiling, state.concurrency + 1),
                    interval_s=max(self._floor, state.interval_s - 0.125),
                    samples=(),
                    median_s=median(samples),
                    ready_at=cooldown,
                )
            else:
                state = replace(state, samples=samples, ready_at=cooldown)
        else:
            state = replace(state, samples=(), ready_at=cooldown)
        self._states[host] = state
