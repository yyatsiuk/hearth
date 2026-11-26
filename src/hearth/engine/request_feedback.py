"""One observation per actual request; queueing is outside its latency measurement."""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx

from hearth.engine.detect import network_kind
from hearth.policy import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_budget import RequestBudget
from hearth.request_context import Job, current_job, request_scope


@dataclass(frozen=True)
class RequestFeedback:
    gate: Gatekeeper
    url: str
    budget: RequestBudget | None = None
    started: float = field(default_factory=time.monotonic)
    job: Job = field(default_factory=current_job.get)

    def headers(
        self, http_status: int, headers: Mapping[str, str], *, responding_url: str | None = None
    ) -> None:
        if isinstance(self.gate, PolicyGate):
            self.gate.record_cooldown(
                responding_url or self.url, headers.get("retry-after"), http_status=http_status
            )

    def record(
        self,
        status: str,
        http_status: int | None = None,
        *,
        latency_s: float | None = None,
    ) -> None:
        if isinstance(self.gate, PolicyGate):
            with request_scope(self.job):
                self.gate.record_response(
                    self.url,
                    status=status,
                    http_status=http_status,
                    latency_s=max(
                        0.001,
                        latency_s if latency_s is not None else time.monotonic() - self.started,
                    ),
                )

    def failure(self, error: BaseException | None) -> None:
        if self.budget is not None and self.budget.probe:
            # Bulk pacing halves and doubles on each timeout; ten API probes cut at 1.5 s
            # stretched one host's spacing to minutes and stalled a batch (2026-11-25 run).
            return
        if isinstance(error, asyncio.CancelledError):
            if self.budget and self.budget.expired:
                self.record("timeout")
        elif isinstance(error, (TimeoutError, httpx.TimeoutException)) or (
            error is not None and network_kind(str(error)) == "timeout"
        ):
            self.record("timeout")
