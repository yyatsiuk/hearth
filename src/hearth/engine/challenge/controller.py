"""Automatic recovery policy, budget and cache boundaries."""

import asyncio
import time
from contextlib import AsyncExitStack, nullcontext

from hearth.config import Settings
from hearth.engine.challenge.quality import has_reading
from hearth.engine.challenge.reader import RecoveryRead, read_with_artifact
from hearth.engine.challenge.teardown import FRESH_RESERVE_S, KEPT_RESERVE_S
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import RECOVERY_RATE_LIMIT_STEP
from hearth.policy.throttle import asks_to_wait
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import current_budget, request_deadline
from hearth.request_context import copies_allowed, current_job, glancing

# These verdicts contain actual bot-challenge evidence. A plain 403 may instead be ACLs.
BOT_CHALLENGES = frozenset(
    {"cloudflare_challenge", "datadome", "perimeterx", "akamai", "waf_generic"}
)
# The least time an attempt is started with: launching its Chrome, a check clearing on its
# own and the page settling. Measured 2026-11-26: FlightAware's check cleared and the page
# settled 7.0 s after the attempt began, TickPick's 14.3 s with its capture; in the
# November 20 study the longest win left about 12 s for recovery after the ordinary read.
MIN_ATTEMPT_S = 10.0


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
            document.status == "blocked"
            and "browser_recovery_skipped_deadline" in document.diagnostics.warnings
        ):
            return False
        if (
            document.tier != "browser_recovery"
            and "browser_recovery" not in document.diagnostics.warnings
        ):
            return True
        return has_reading(document) and await self.allowed(document) and self.enabled(options)

    async def recover(  # noqa: PLR0911 - admission and failure verdicts
        self, document: Document, options: ScrapeOptions, deadline: float, keep_s: float = 0.0
    ) -> RecoveryRead | None:
        """One attempt, leaving `keep_s` of the read's time for what follows it (a copy)."""
        if (
            not self.enabled(options)
            or document.status != "blocked"
            or not document.block
            or document.block.kind not in BOT_CHALLENGES
            or _asks_to_wait(document)
        ):
            return None
        if not await self.allowed(document) or not self.enabled(options):
            return None
        # One budget: the attempt runs inside the read's own deadline and is not started when
        # it cannot finish there (docs/DESIGN.md section 5, One budget).
        close_s = (
            KEPT_RESERVE_S
            if self.settings.browser_recovery.profile == "persistent"
            else FRESH_RESERVE_S
        )
        reserve = close_s + keep_s
        if self._attempt_s(deadline, reserve) is None:
            return RecoveryRead(
                _noted(document, "browser_recovery_skipped_deadline"), retained_original=True
            )
        budget = current_budget.get()
        async with AsyncExitStack() as capacity:
            # Keep the ordinary global tab limit as well as the process-specific cap.
            wait_until = (
                None
                if budget and budget.exclude_queue
                else request_deadline(deadline) - (self._floor + reserve)
            )
            if budget and budget.wall_deadline is not None:
                wait_until = budget.wall_deadline - (self._floor + reserve)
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
            if (seconds := self._attempt_s(deadline, reserve)) is None:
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
        if _asks_to_wait(candidate):
            return RecoveryRead(
                candidate.model_copy(
                    update={
                        "status": "blocked",
                        "block": BlockInfo(
                            kind="rate_limited",
                            evidence="Recovery received a rate limit",
                            suggestion=RECOVERY_RATE_LIMIT_STEP,
                        ),
                        "markdown": "",
                    }
                )
            )
        # The check cleared and the site then sent the recovery browser to its home or error
        # page: that answers for the address, and the check that stopped the ordinary read no
        # longer describes it (a publisher's old DOI address returned a journal's front page).
        if has_reading(candidate) or landed_elsewhere(candidate):
            return recovered
        # Retain the original, meaningful wall verdict; retain only bounded diagnostics.
        return RecoveryRead(
            with_failed_recovery(document, candidate.meta),
            retained_original=True,
        )

    def _attempt_s(self, deadline: float, reserve: float) -> float | None:
        """The attempt's own limit inside the time left, or None when it cannot finish."""
        left = request_deadline(deadline) - time.monotonic() - reserve
        seconds = min(self.settings.browser_recovery.timeout_s, left)
        return seconds if seconds >= self._floor else None

    @property
    def _floor(self) -> float:
        # A configured limit below the floor is the operator's own choice of attempt.
        return min(MIN_ATTEMPT_S, self.settings.browser_recovery.timeout_s)


def landed_elsewhere(document: Document) -> bool:
    """A reading that says the redirect ended on the site's home or error page."""
    return (
        document.status == "not_found"
        and document.block is not None
        and document.block.kind in {"home_redirect", "error_redirect"}
    )


def _asks_to_wait(document: Document) -> bool:
    """A 429, or a 403 or 503 whose Retry-After the recovery browser saw on the final response."""
    retry = document.meta.get("retry_after")
    return asks_to_wait(document.http_status, retry or None)


def failed_recovery(document: Document) -> bool:
    """A public reading that still ended blocked after an actual recovery attempt."""
    return document.status == "blocked" and (
        "browser_recovery_failed" in document.diagnostics.warnings
        or (
            document.block is not None
            and document.block.kind == "rate_limited"
            and (document.tier == "browser_recovery" or "recovery_main_statuses" in document.meta)
        )
    )


def same_with_recovery(document: Document) -> bool:
    """A reading taken with recovery off that a read with it on would get unchanged.

    Recovery acts only on a read a bot check blocked (`recover`), so an ok reading of the
    page itself is the same either way. A block is not: the cache keeps reads with and
    without recovery apart (cache.py) so a remembered block does not stop the attempt.
    """
    warnings = set(document.diagnostics.warnings)
    return (
        document.ok
        and document.tier not in {"fallback", "browser_recovery", "browser_http"}
        and not warnings & {"archived_copy", "open_copy", "browser_recovery"}
        and not document.meta.get("read_instead")
    )


def with_failed_recovery(document: Document, meta: dict[str, str]) -> Document:
    return _noted(document, "browser_recovery_failed").model_copy(
        update={"meta": {**document.meta, **meta}}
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
