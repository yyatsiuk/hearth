"""Synthetic page traffic through the real shared host gate, with no network access."""

import asyncio
from contextlib import nullcontext

from hearth.config import PolicySettings, Settings
from hearth.models import BlockInfo, DocStats, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.reading.request_budget import RequestBudget, network_slot
from hearth.request_context import current_job, standing_in
from tests.support.fake_engine import page

DEFAULT_POLICY = PolicySettings(allow_private_hosts=True)


class PacedReader:
    def __init__(
        self,
        seconds: float,
        *,
        measure_site: bool = True,
        policy: PolicySettings = DEFAULT_POLICY,
    ) -> None:
        self.seconds = seconds
        self.measure_site = measure_site
        self.starts: list[tuple[str, float]] = []
        self.active = self.peak = 0
        self.gate = PolicyGate(Settings(policy_defaults=policy), random=lambda: 0.5)

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        options = options or ScrapeOptions()
        bulk = current_job.get() == "batch" and standing_in.get() is None
        budget = RequestBudget(options.budget_s, exclude_queue=bulk)
        try:
            async with budget, network_slot(self.gate, url) as lease:
                assert lease.admission.allowed
                await lease.acknowledge()
                self.starts.append((url, asyncio.get_running_loop().time()))
                self.active += 1
                self.peak = max(self.peak, self.active)
                try:
                    with budget.timing.site.measure() if self.measure_site else nullcontext():
                        await asyncio.sleep(self.seconds)
                finally:
                    self.active -= 1
        except HostCooldown as pause:
            return pause.document(url)
        except TimeoutError:
            doc = page(url, text="")
            return doc.model_copy(
                update={
                    "status": "error",
                    "error": "Read timed out",
                    "block": BlockInfo(
                        kind="timeout", evidence="Read timed out", suggestion="Retry"
                    ),
                }
            )
        text = "The fixture publisher reported the final figure after the latest review. " * 20
        return page(url, text=text).model_copy(update={"stats": DocStats(words=len(text.split()))})

    async def close(self) -> None:
        pass
