"""One public read budget across all parts of an offers call."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from hearth.daemon.offer_refusals import PublisherRefusals, daemon_refusals
from hearth.models import Document
from hearth.offers.cars.contracts import Read, ReadTarget
from hearth.offers.cars.history.web import ReadURL
from hearth.offers.cars.pacing import spacing_s
from hearth.offers.cars.scheduler import _SPACING_S, _host, host_key
from hearth.offers.cars.source_reads import wall_status


@dataclass
class PublicReads:
    max_per_host: int | None = 2
    # A topic with its own bounded series names the hosts that need more than the cap.
    host_caps: dict[str, int] = field(default_factory=dict)
    slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(2))
    hosts: dict[str, asyncio.Lock] = field(default_factory=dict)
    stopped: dict[str, Document] = field(default_factory=dict)
    started: dict[str, float] = field(default_factory=dict)
    counts: Counter[str] = field(default_factory=Counter)
    shared: dict[ReadTarget, Document] = field(default_factory=dict)
    refusals: PublisherRefusals = field(default_factory=daemon_refusals)

    async def fetch(
        self,
        url: str,
        host: str,
        source: str,
        operation: Callable[[], Awaitable[Document]],
        *,
        share: ReadTarget | None = None,
    ) -> Document:
        async with self.hosts.setdefault(host, asyncio.Lock()):
            if share is not None and share in self.shared:
                return self.shared[share]
            if prior := self.stopped.get(host) or self.stopped.get(source):
                return Document(
                    url=url,
                    final_url=url,
                    status="blocked",
                    error="Publisher already refused a read.",
                    fetched_at=prior.fetched_at,
                )
            if remembered := self.refusals.answer(url, (host, source)):
                return remembered
            cap = self.host_caps.get(host, self.max_per_host)
            if cap is not None and self.counts[host] >= cap:
                return Document(
                    url=url,
                    final_url=url,
                    status="error",
                    error="Per-host read budget reached.",
                    fetched_at=datetime.now(UTC),
                )
            loop = asyncio.get_running_loop()
            wait = self.started.get(host, 0) + spacing_s(host, _SPACING_S) - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            async with self.slots:
                self.started[host] = loop.time()
                self.counts[host] += 1
                doc = await operation()
            if wall := wall_status(doc):
                self.stopped[host] = doc
                self.stopped[source] = doc
                if wall == "refused":
                    self.refusals.remember((host, source), doc)
            elif doc.ok:
                self.refusals.answered((host, source))
            if share is not None:
                self.shared[share] = doc
            return doc

    async def read(self, read: Read, target: ReadTarget) -> Document:
        key = target if target.source == "vpic" or target.role == "subject" else None
        return await self.fetch(
            target.url, _host(target), target.source, lambda: read(target), share=key
        )

    def wrap(self, read: Read) -> Read:
        async def admitted(target: ReadTarget) -> Document:
            return await self.read(read, target)

        return admitted

    def wrap_url(self, read: ReadURL) -> ReadURL:
        async def admitted(url: str) -> Document:
            host = host_key(url)
            return await self.fetch(url, host, host, lambda: read(url))

        return admitted
