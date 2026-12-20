"""One bounded optional transport attempt after a typed resource meets a bot wall."""

import asyncio
import logging
import time
from dataclasses import dataclass

from hearth.config import Settings
from hearth.egress.errors import EgressUnavailable
from hearth.engine.challenge.controller import BOT_CHALLENGES
from hearth.engine.direct.client import RawResource, looks_direct
from hearth.engine.direct.resources import from_raw
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.policy.gate import PolicyGate
from hearth.policy.throttle import asks_to_wait
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import RequestBudget, request_deadline
from hearth.request_context import copies_allowed, current_job, glancing

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class HTTPRead:
    document: Document
    raw: RawResource


class BrowserHTTP:
    def __init__(self, settings: Settings, gate: Gatekeeper) -> None:
        self._settings, self.gate = settings, gate

    @property
    def settings(self) -> Settings:
        return self.gate.settings if isinstance(self.gate, PolicyGate) else self._settings

    def enabled(self, options: ScrapeOptions, *, public_html: bool = False) -> bool:
        if glancing.get() or not copies_allowed.get() or current_job.get() == "crawl":
            return False
        if options.browser_http is None and current_job.get() in {"batch", "eval"}:
            return False
        if options.browser_http is not None:
            return options.browser_http
        config = self.settings.browser_http
        return config.public_html if public_html else config.enabled

    def options(self, options: ScrapeOptions, url: str) -> ScrapeOptions:
        enabled = self.enabled(options, public_html=not looks_direct(url))
        return options.model_copy(update={"browser_http": enabled})

    async def allowed(self, document: Document) -> bool:
        for url in {document.url, document.final_url}:
            admission = await self.gate.allows(url)
            if not admission.allowed or not admission.retry_on_block:
                return False
        return True

    async def can_reuse(self, document: Document, options: ScrapeOptions) -> bool:
        return document.tier != "browser_http" or (
            await self.allowed(document) and self.enabled(options)
        )

    async def recover(  # noqa: PLR0911 - admission, terminal and optional-failure verdicts
        self, document: Document | None, raw: RawResource, options: ScrapeOptions, deadline: float
    ) -> HTTPRead | None:
        if (
            not self.enabled(options)
            or document is None
            or document.status != "blocked"
            or not document.block
            or document.block.kind not in BOT_CHALLENGES
            or raw.status == 401
            or asks_to_wait(raw.status, raw.headers.get("retry-after"), raw.headers)
        ):
            return None
        if not await self.allowed(document) or not self.enabled(options):
            return None
        seconds = min(
            self.settings.browser_http.timeout_s,
            request_deadline(deadline) - time.monotonic() - 0.5,
        )
        if seconds < 1:
            return None
        try:
            from hearth.engine.impersonate.client import BrowserHTTPClient  # noqa: PLC0415

            async with (
                RequestBudget(seconds, exclude_queue=current_job.get() == "batch"),
                BrowserHTTPClient(self.gate) as client,
            ):
                candidate = await client.fetch(raw.url, timeout=seconds)
            parsed = await asyncio.to_thread(
                from_raw,
                candidate,
                deadline=request_deadline(deadline),
                first_page=options.first_page,
            )
        except (EgressUnavailable, asyncio.CancelledError):
            raise
        except Exception as exc:
            # Optional package absence, a transport error or timeout preserves the original wall.
            log.info("Browser HTTP attempt failed (%s)", type(exc).__name__)
            return HTTPRead(
                _noted(
                    document,
                    "browser_http_unavailable"
                    if isinstance(exc, ImportError)
                    else "browser_http_failed",
                ),
                raw,
            )
        limited = asks_to_wait(
            candidate.status, candidate.headers.get("retry-after"), candidate.headers
        )
        if limited:
            parsed = Document(
                url=candidate.url,
                final_url=candidate.final_url,
                status="blocked",
                http_status=candidate.status,
                fetched_at=candidate.fetched_at,
                block=BlockInfo(
                    kind="rate_limited",
                    evidence="Browser HTTP received a rate limit",
                    suggestion="Wait before retrying.",
                ),
            )
        if parsed is not None and (parsed.ok or limited):
            if parsed.ok and (not await self.allowed(parsed) or not self.enabled(options)):
                return None
            parsed = _noted(parsed, "browser_http").model_copy(update={"tier": "browser_http"})
            if limited and "retry-after" in candidate.headers:
                parsed = parsed.model_copy(
                    update={
                        "meta": {**parsed.meta, "retry_after": candidate.headers["retry-after"]}
                    }
                )
            return HTTPRead(parsed, candidate)
        return HTTPRead(_noted(document, "browser_http_no_content"), raw)


def _noted(document: Document, warning: str) -> Document:
    return document.model_copy(
        update={
            "diagnostics": document.diagnostics.model_copy(
                update={"warnings": (*document.diagnostics.warnings, warning)}
            )
        }
    )
