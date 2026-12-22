"""One observation per actual request; queueing is outside its latency measurement."""

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx

from hearth.egress.errors import network_kind
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import RequestBudget
from hearth.request_context import Job, current_job, request_scope

# Statuses that ask any client to slow down; they count on every attempt (throttle.py).
RATE_STATUSES = frozenset({429, 503})


def pacing_status(status: str, http_status: int | None, *, plain: bool) -> str:
    """What one response teaches the host's adaptive pacing (throttle.py).

    A refusal or a wall answering hearth's own plain request for a page (401, 403, 406, a
    challenge) says the site wants a browser, which hearth then renders; it is not a rate
    signal. Counted as one, it took a host to one request every few seconds and cut off the
    first result in 8 of 16 evidence calls (docs/DESIGN.md section 10, Rank order at a
    host). Nor is silence: some sites never answer a client that is no browser, while Chrome
    reads them in a second or two, and one such request took a batch to one page at a time
    (2026-12-22). A rate status, and anything the render meets, a timeout too, still count.
    """
    if not plain or http_status in RATE_STATUSES:
        return status
    return {"blocked": "refused_plain", "timeout": "unanswered_plain"}.get(status, status)


@dataclass(frozen=True)
class RequestFeedback:
    gate: Gatekeeper
    url: str
    budget: RequestBudget | None = None
    started: float = field(default_factory=time.monotonic)
    job: Job = field(default_factory=current_job.get)
    plain: bool = False  # hearth's own plain request for a page the browser can read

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
                    status=pacing_status(status, http_status, plain=self.plain),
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
