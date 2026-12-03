"""Join opt-in recovery to the engine without weakening policy or cache boundaries."""

import time
from collections.abc import Awaitable, Callable
from typing import Protocol

from hearth.cache.store import SQLiteCache
from hearth.config import Settings
from hearth.fallback.credits import CreditLedger
from hearth.fallback.firecrawl import FirecrawlClient
from hearth.fallback.settings import FirecrawlSettings
from hearth.models import Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.ports import DocumentCache, Gatekeeper
from hearth.reading.request_budget import request_deadline
from hearth.text.urls import normalize_url

# Firecrawl answered in 8-18 s when it was used. A call cut off by the request deadline
# is charged and returns nothing, so none starts with less time left than this.
MIN_PROVIDER_S = 15.0


class FallbackProvider(Protocol):
    async def recover(
        self,
        document: Document,
        *,
        timeout_s: float = 30,
        admit: Callable[[], Awaitable[bool]] | None = None,
    ) -> Document: ...

    async def close(self) -> None: ...


class FallbackRouter:
    def __init__(
        self,
        settings: Settings,
        gate: Gatekeeper,
        cache: DocumentCache,
        provider: FallbackProvider | None = None,
    ) -> None:
        self._settings, self._gate, self._provider = settings, gate, provider
        self._ledger = CreditLedger(cache.path if isinstance(cache, SQLiteCache) else None)
        self._clients: dict[FirecrawlSettings, FirecrawlClient] = {}

    @property
    def settings(self) -> FirecrawlSettings:
        current = self._gate.settings if isinstance(self._gate, PolicyGate) else self._settings
        return current.fallback.firecrawl

    async def _allowed(self, url: str) -> bool:
        # Paid disclosure requires the production gate's unconditional public-address
        # check. A custom admission-only test double cannot opt out of that check.
        return (
            isinstance(self._gate, PolicyGate) and (await self._gate.allows_fallback(url)).allowed
        )

    async def options(self, url: str, options: ScrapeOptions) -> ScrapeOptions:
        requested = self.settings.enabled if options.fallback is None else options.fallback
        enabled = requested and await self._allowed(url)
        return options.model_copy(update={"fallback": enabled})

    async def can_reuse(self, document: Document, options: ScrapeOptions) -> bool:
        if (
            document.status == "blocked"
            and "fallback_skipped_deadline" in document.diagnostics.warnings
        ):
            return False
        if document.meta.get("provider") != "firecrawl":
            return True
        return bool(options.fallback) and await self._admit_document(document)

    async def _admit_document(self, document: Document) -> bool:
        return await self._allowed(document.url) and await self._allowed(document.final_url)

    async def recover(
        self,
        document: Document,
        options: ScrapeOptions,
        deadline: float,
        *,
        requested: bool | None = None,
    ) -> Document:
        if (
            document.status != "blocked"
            or not options.fallback
            or document.http_status == 429
            or (document.block and document.block.kind in {"rate_limited", "http_429"})
            or document.meta.get("retry_after")
        ):
            return document
        if not await self._admit_document(document):
            return _withheld(document)
        remaining = request_deadline(deadline) - time.monotonic()
        if remaining < MIN_PROVIDER_S:
            return _skipped(document, remaining)
        config = self.settings
        if self._provider is not None:
            provider: FallbackProvider = self._provider
        else:
            if config not in self._clients:
                self._clients[config] = FirecrawlClient(config, self._ledger, gate=self._gate)
            provider = self._clients[config]

        async def admit() -> bool:
            if not await self._admit_document(document):
                return False
            current = self.settings
            # Queuing must not retain revoked defaults or a replaced credential/cap.
            return (requested is True or current.enabled) and config.model_dump(
                exclude={"enabled"}
            ) == current.model_dump(exclude={"enabled"})

        return await provider.recover(
            document.model_copy(update={"final_url": normalize_url(document.final_url)}),
            timeout_s=remaining,
            admit=admit,
        )

    async def close(self) -> None:
        if self._provider:
            await self._provider.close()
        for client in self._clients.values():
            await client.close()


def _withheld(document: Document) -> Document:
    return _noted(document, "Firecrawl fallback was withheld by policy.", "fallback_policy")


def _skipped(document: Document, remaining: float) -> Document:
    note = (
        f"Firecrawl fallback was not started: {max(0, remaining):.0f} s of the request's time "
        f"were left and a paid read needs about {MIN_PROVIDER_S:.0f} s."
    )
    return _noted(document, note, "fallback_skipped_deadline")


def _noted(document: Document, note: str, warning: str) -> Document:
    block = document.block
    if block:
        block = block.model_copy(update={"suggestion": f"{block.suggestion} {note}"})
    return document.model_copy(
        update={
            "block": block,
            "diagnostics": document.diagnostics.model_copy(
                update={"warnings": (*document.diagnostics.warnings, warning)}
            ),
        }
    )
