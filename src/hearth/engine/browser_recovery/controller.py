"""Automatic recovery policy, budget and cache boundaries."""

import asyncio
import time
from contextlib import AsyncExitStack, nullcontext

from hearth.config import Settings
from hearth.engine.ad_notice import ad_block_notice
from hearth.engine.browser_recovery.reader import RecoveryRead, read_with_artifact
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_budget import current_budget, request_deadline
from hearth.request_context import copies_allowed, current_job, glancing

# These verdicts contain actual bot-challenge evidence. A plain 403 may instead be ACLs.
BOT_CHALLENGES = frozenset(
    {"cloudflare_challenge", "datadome", "perimeterx", "akamai", "waf_generic"}
)


class BrowserRecovery:
    def __init__(self, settings: Settings, gate: Gatekeeper, slots: asyncio.Semaphore) -> None:
        self._settings, self.gate, self.slots = settings, gate, slots
        # Each recovery owns a whole Chrome process, not just another tab.
        self.processes = asyncio.Semaphore(2)

    @property
    def settings(self) -> Settings:
        return self.gate.settings if isinstance(self.gate, PolicyGate) else self._settings

    def enabled(self, options: ScrapeOptions) -> bool:
        if glancing.get() or not copies_allowed.get() or current_job.get() == "crawl":
            return False
        if options.browser_recovery is None and current_job.get() in {"batch", "eval"}:
            return False
        return (
            self.settings.browser_recovery.enabled
            if options.browser_recovery is None
            else options.browser_recovery
        )

    def options(self, options: ScrapeOptions) -> ScrapeOptions:
        return options.model_copy(update={"browser_recovery": self.enabled(options)})

    async def allowed(self, document: Document) -> bool:
        for url in {document.url, document.final_url}:
            admission = await self.gate.allows(url)
            if not admission.allowed or not admission.retry_on_block:
                return False
        return True

    async def can_reuse(self, document: Document, options: ScrapeOptions) -> bool:
        if (
            document.tier != "browser_recovery"
            and "browser_recovery" not in document.diagnostics.warnings
        ):
            return True
        return await self.allowed(document) and self.enabled(options)

    async def recover(  # noqa: PLR0911 - admission and failure verdicts
        self, document: Document, options: ScrapeOptions, deadline: float
    ) -> RecoveryRead | None:
        if (
            not self.enabled(options)
            or document.status != "blocked"
            or not document.block
            or document.block.kind not in BOT_CHALLENGES
            or document.http_status == 429
            or document.meta.get("retry_after")
        ):
            return None
        if not await self.allowed(document) or not self.enabled(options):
            return None
        seconds = self.settings.browser_recovery.timeout_s
        reserve = 12 if self.settings.browser_recovery.profile == "persistent" else 2
        budget = current_budget.get()
        if budget is not None and options.timeout_s is None:
            # Kept cookies need time for Chrome's graceful flush, beyond normal cleanup.
            budget.extend_to(seconds + reserve + 1)
        if request_deadline(deadline) - time.monotonic() < seconds + reserve:
            return RecoveryRead(
                _noted(document, "browser_recovery_skipped_deadline"), retained_original=True
            )
        async with AsyncExitStack() as capacity:
            # Keep the ordinary global tab limit as well as the process-specific cap.
            wait_until = (
                None
                if budget and budget.exclude_queue
                else request_deadline(deadline) - (seconds + reserve)
            )
            try:
                async with asyncio.timeout_at(wait_until):
                    with budget.queued() if budget is not None else nullcontext():
                        await capacity.enter_async_context(self.processes)
                        await capacity.enter_async_context(self.slots)
            except TimeoutError:
                # A busy optional tier must not consume the wall's remaining reply time.
                return RecoveryRead(
                    _noted(document, "browser_recovery_skipped_deadline"), retained_original=True
                )
            if not await self.allowed(document) or not self.enabled(options):
                return None
            if budget is not None and options.timeout_s is None:
                budget.extend_to(seconds + reserve + 1)
            if request_deadline(deadline) - time.monotonic() < seconds + reserve:
                return RecoveryRead(
                    _noted(document, "browser_recovery_skipped_deadline"), retained_original=True
                )
            recovered = await read_with_artifact(
                document.url,
                budget_s=seconds,
                settings=self.settings,
                gate=self.gate,
                options=options,
            )
        candidate = recovered.document
        if candidate.http_status == 429 or candidate.meta.get("retry_after"):
            return RecoveryRead(
                candidate.model_copy(
                    update={
                        "status": "blocked",
                        "block": BlockInfo(
                            kind="rate_limited",
                            evidence="Recovery received a rate limit",
                            suggestion="Wait for the reported Retry-After before retrying.",
                        ),
                        "markdown": "",
                    }
                )
            )
        # A page that answered refused ads with a notice is a wall too (ad_notice.py).
        if (
            candidate.ok
            and "thin_content" not in candidate.diagnostics.warnings
            and ad_block_notice(candidate) is None
        ):
            return recovered
        # Retain the original, meaningful wall verdict; retain only bounded diagnostics.
        return RecoveryRead(
            _noted(document, "browser_recovery_failed").model_copy(
                update={
                    "meta": {**document.meta, **candidate.meta},
                }
            ),
            retained_original=True,
        )


def _noted(document: Document, warning: str) -> Document:
    return document.model_copy(
        update={
            "diagnostics": document.diagnostics.model_copy(
                update={
                    "warnings": (*document.diagnostics.warnings, warning),
                }
            )
        }
    )
