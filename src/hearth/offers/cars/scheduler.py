"""Schedule paced reads within one car research request."""

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from hearth.engine.adapters.official_urls import target as official_target
from hearth.offers.cars.contracts import (
    Batch,
    CarQuery,
    Provider,
    Read,
    ReadTarget,
)
from hearth.offers.cars.marketplaces.alternate import Run
from hearth.offers.cars.pacing import spacing_s
from hearth.offers.cars.source_reads import (
    _attempt,
    _coverage,
)

log = logging.getLogger(__name__)
_READ_CAP = 8
_HOST_CAP = 2
_SPACING_S = 3.0
_READ_DEADLINE_S = 55.0
_CALL_DEADLINE_S = 115.0


def host_key(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _host(target: ReadTarget) -> str:
    adapter = official_target(target.url) if target.source == "nhtsa" else None
    return host_key(adapter.endpoint if adapter and adapter.kind == "vehicle" else target.url)


@dataclass(slots=True)
class _Queue:
    deadline: float
    total: int = 0
    seen: set[str] = field(default_factory=set)
    counts: Counter[str] = field(default_factory=Counter)
    stopped: set[str] = field(default_factory=set)
    started: dict[str, float] = field(default_factory=dict)

    def reserve(self, target: ReadTarget, host: str, read_cap: int) -> Batch | None:
        reason = None
        if target.source in self.stopped or host in self.stopped:
            reason = "Publisher already refused a read."
        elif target.url in self.seen:
            reason = "This address was already selected."
        elif (
            self.total >= read_cap
            or self.counts[host] >= _HOST_CAP
            or asyncio.get_running_loop().time() >= self.deadline
        ):
            reason = "Public read budget reached."
        if reason:
            return _coverage(target, "skipped", reason)
        self.seen.add(target.url)
        self.total += 1
        self.counts[host] += 1
        return None

    async def read(
        self, q: CarQuery, read: Read, provider: Provider, target: ReadTarget, host: str
    ) -> Batch:
        loop = asyncio.get_running_loop()
        if host in self.started:
            ready = self.started[host] + spacing_s(host, _SPACING_S)
            await asyncio.sleep(max(0, min(self.deadline, ready) - loop.time()))
        if loop.time() >= self.deadline:
            return _coverage(target, "skipped", "Public read deadline reached.")
        self.started[host] = loop.time()
        batch = await _attempt(
            q, read, provider, target, min(self.deadline, self.started[host] + _READ_DEADLINE_S)
        )
        if any(c.status in {"refused", "paywall"} for c in batch.coverage):
            self.stopped.update((target.source, host))
        return batch


async def _stage(
    q: CarQuery,
    read: Read,
    queue: _Queue,
    providers: dict[str, Provider],
    targets: tuple[ReadTarget, ...],
    *,
    read_cap: int = _READ_CAP,
) -> tuple[Batch, ...]:
    pending = list(enumerate(targets))
    batches: dict[int, Batch] = {}
    while pending:
        active: set[str] = set()
        wave: dict[int, asyncio.Task[Batch]] = {}
        remaining: list[tuple[int, ReadTarget]] = []
        async with asyncio.TaskGroup() as group:
            for index, target in pending:
                host = _host(target)
                # CarMax's refusal teardown can close the shared browser under another read.
                alone = (
                    not q.urls
                    and q.kind == "listings"
                    and ("carmax" in active or target.source == "carmax")
                )
                if (
                    len(wave) == 2
                    or not {host, target.source}.isdisjoint(active)
                    or (wave and alone)
                ):
                    remaining.append((index, target))
                elif (provider := providers.get(target.source)) is None or not provider.matches(
                    target.url
                ):
                    # Generated routes may not be included in a reply without a public binding.
                    log.warning("A car provider proposed an unsupported address")
                elif skipped := queue.reserve(target, host, read_cap):
                    batches[index] = skipped
                else:
                    active.update((host, target.source))
                    wave[index] = group.create_task(queue.read(q, read, provider, target, host))
        batches.update({index: task.result() for index, task in wave.items()})
        pending = remaining
    return tuple(batches[index] for index in sorted(batches))


def _runner(read: Read, queue: _Queue, providers: dict[str, Provider], cap: int = _READ_CAP) -> Run:
    async def run(
        q: CarQuery, targets: tuple[ReadTarget, ...], extra: int | None
    ) -> tuple[Batch, ...]:
        limit = cap if extra is None else queue.total + extra
        return await _stage(q, read, queue, providers, targets, read_cap=limit)

    return run
