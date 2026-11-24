"""Adaptive host limits. Immutable samples; one scheduler-owned state per hostname."""

import math
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from statistics import median

from hearth.models import BlockInfo, Document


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


def _pause_block(host: str, reset: float, now: datetime) -> BlockInfo:
    try:
        end = datetime.fromtimestamp(math.ceil(reset), UTC)
        until = end.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        # Retry-After can exceed the calendar's range. Keep the entire pause.
        until = "beyond year 9999 UTC"
    seconds = math.ceil(reset - now.timestamp())
    when = f"in {seconds} s" if seconds > 0 else "reported pause has ended"
    return BlockInfo(
        kind="rate_limited",
        evidence=f"{host} limited requests until {until} ({when}).",
        suggestion=(
            "Use another source or come back after the pause ends."
            if seconds > 0
            else "Use another source or read the page now."
        ),
    )


def reported_pause(document: Document, now: datetime) -> BlockInfo | None:
    """Recompute the countdown when an earlier batch row or saved search is displayed."""
    host = document.meta.get("host_pause_host")
    if not host or not document.block or document.block.kind != "rate_limited":
        return None
    try:
        reset = float(document.meta["host_pause_until"])
    except (KeyError, ValueError):
        return None
    return _pause_block(host, reset, now) if math.isfinite(reset) else None


class HostCooldown(PermissionError):
    """The host's requested pause outlasts this read. No request was sent."""

    def __init__(self, host: str, remaining_s: float) -> None:
        self.observed = datetime.now(UTC)
        self.host = host
        self.reset = self.observed.timestamp() + remaining_s
        self.block = _pause_block(host, self.reset, self.observed)
        super().__init__(self.block.evidence)

    def describe(self, document: Document) -> Document:
        meta = {**document.meta, "host_pause_until": str(self.reset), "host_pause_host": self.host}
        return document.model_copy(update={"block": self.block, "meta": meta})

    def document(self, url: str) -> Document:
        return self.describe(
            Document(
                url=url,
                final_url=url,
                status="blocked",
                fetched_at=self.observed,
            )
        )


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
