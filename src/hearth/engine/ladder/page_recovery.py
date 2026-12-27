"""Choose the live or cached recovery path for one public page."""

from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from dataclasses import replace
from urllib.parse import urlsplit

from hearth.egress.browser_errors import browser_error_label
from hearth.egress.errors import EgressUnavailable, network_kind, reader_phase
from hearth.engine.adapters import reddit
from hearth.engine.archive.reader import CopyReader
from hearth.engine.browser.pass_use import PassUse
from hearth.engine.challenge.controller import BrowserRecovery, with_failed_recovery
from hearth.engine.detect.checks import archived_check
from hearth.engine.direct.public_html_http import refused_public_http
from hearth.engine.ladder import outcomes
from hearth.engine.ladder.public import PublicLadder
from hearth.engine.ladder.recent_checks import RecentChecks
from hearth.engine.ladder.sibling_refusals import SiblingRefused, record_refusal, watching
from hearth.engine.ladder.signed_in import MET_CHECK, BulkAfterCheck, after_check
from hearth.engine.ladder.transient_retry import after_gateway_error
from hearth.engine.result import ScrapeResult
from hearth.models import Document, ScrapeOptions
from hearth.policy.host_pause import HostCooldown
from hearth.ports import Gatekeeper
from hearth.reading.early_answer import reply_left
from hearth.reading.steps import timed
from hearth.request_context import copies_allowed, current_job, glancing, standing_in

log = logging.getLogger(__name__)


class PageRecovery:
    def __init__(
        self,
        *,
        public: PublicLadder,
        copies: CopyReader,
        challenge: BrowserRecovery,
        checks: RecentChecks,
        gate: Gatekeeper,
        passes: PassUse,
        unlock_available: bool,
    ) -> None:
        self.public = public
        self.copies = copies
        self.challenge = challenge
        self.checks = checks
        self.gate = gate
        self.passes = passes
        self.unlock_available = unlock_available

    async def live(  # noqa: PLR0911 - terminal results must not enter recovery
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        retry_on_block: bool,
        cache_options: ScrapeOptions,
    ) -> ScrapeResult:
        """The ladder, then an open or archived copy when the page is blocked or gone."""
        if (failure := await self.recent(url, cache_options, retry_on_block)) is not None:
            return ScrapeResult(failure, remembered_recovery=True)
        try:
            async with watching(url, options):
                with reader_phase("ordinary"):
                    result = await self.public.read(url, options, deadline, retry_on_block)
                    if retry_on_block:
                        result = await after_gateway_error(
                            result,
                            url,
                            deadline,
                            self.gate,
                            lambda: self.public.read(url, options, deadline, retry_on_block),
                        )
        except (HostCooldown, EgressUnavailable, SiblingRefused, asyncio.CancelledError):
            raise
        except Exception as exc:
            # A host that no longer resolves is a gone page; other failures stay errors.
            message = str(exc).splitlines()[0] if str(exc) else "timeout"
            failed = ScrapeResult(outcomes.error(url, message))
            if network_kind(message) != "dns":
                # The person's own browser may answer where the site ended this reader's
                # connection; connected_browser/after_check.py decides which failures.
                answered = await timed(
                    "owner", self._signed_in(url, options, deadline, failed, retry_on_block)
                )
                if answered.replaced is not None:
                    return answered
                raise
            recovered = await timed("copy", self.copies.read(url, options, deadline, failed))
            if recovered is failed:
                raise
            return recovered
        outcomes.retain_batch_refusal(result.document, url, retry_on_block, self.unlock_available)
        if result.stop_recovery:
            return result
        if result.document.status == "blocked" and result.document.block:
            public = outcomes.hint(
                reddit.explain_block(result.document), url, retry_on_block, self.unlock_available
            )
            failure = await self.recent(url, cache_options, retry_on_block, refused=public)
            if failure is not None:
                return replace(result, document=failure, remembered_recovery=True)
            # An interactive puzzle is a terminal observation. Leave every control untouched.
            if result.document.block.kind == "verification_widget":
                return replace(result, stop_recovery=True)
        async with watching(url, options) if not result.document.ok else nullcontext():
            return await self._after_public(url, options, deadline, result, retry_on_block)

    async def cached(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        failed: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        """For a remembered block: the person's own browser for a site he listed; then (or
        when it does not answer) an open or archived copy. The site is not asked again, so
        browser recovery has no part here."""
        if archived_check(failed.document) and (recent := self.checks.get(url)):
            # Recheck Chrome against this URL's public check. Keep the labelled copy
            # if Chrome still cannot answer, without fetching another archive.
            retry = await timed(
                "owner",
                self._signed_in(
                    url, options, deadline, ScrapeResult(recent.public_block()), retry_on_block
                ),
            )
            return retry if retry.replaced is not None else replace(failed, note=retry.note)
        checked = await timed(
            "owner", self._signed_in(url, options, deadline, failed, retry_on_block)
        )
        if checked.replaced is not None:
            return checked
        copied = await timed("copy", self.copies.read(url, options, deadline, failed))
        # Only a copy answers here; anything else leaves the remembered result as it was.
        answer = copied if copied.document.ok else checked
        return replace(answer, note=checked.note or copied.note)

    async def recent(
        self,
        url: str,
        options: ScrapeOptions,
        retry_on_block: bool,
        *,
        refused: Document | None = None,
    ) -> Document | None:
        if not retry_on_block or not options.browser_recovery or options.screenshots:
            return None
        match = self.checks.failed_recovery(url, options, self.gate, refused=refused)
        if match is None:
            return None
        answer, checked_at = match
        return None if await self.passes.newer_than(url, checked_at) else answer

    async def _after_public(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        result: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        # A site the person listed for his own browser goes there first. Recovery needs no
        # person, but he listed the site because the public readers fail on it, and trying
        # recovery first cost about 7 s of each Amazon read before the connected read began
        # (2026-11-20). An unlisted site, or a profile that is not connected, goes on as before.
        result = await timed(
            "owner", self._signed_in(url, options, deadline, result, retry_on_block)
        )
        if result.replaced is not None or result.document.ok:
            return result
        # A public HTTP refusal ends the public reader's reads of the origin. An independent
        # copy can still answer.
        if refused_public_http(result.document):
            copied = await timed("copy", self.copies.read(url, options, deadline, result))
            return replace(copied, note=result.note or copied.note)
        # The copy is looked for meanwhile, and used only if the recovery brings no page.
        beside = (
            self.copies.beside(url, options, deadline, result)
            if self.challenge.answers(result.document, options)
            else None
        )
        try:
            result = await timed("recovery", self._recover_browser(result, options, deadline))
            if result.stop_recovery or result.document.ok:
                return result
            search = (
                self.copies.after_recovery(beside, url, options, deadline, result)
                if beside is not None
                else self.copies.read(url, options, deadline, result)
            )
            copied = await timed("copy", search)
        finally:
            if beside is not None:
                self.copies.leave(beside.task)
        return replace(copied, note=result.note or copied.note)

    async def _signed_in(
        self,
        url: str,
        options: ScrapeOptions,
        deadline: float,
        failed: ScrapeResult,
        retry_on_block: bool,
    ) -> ScrapeResult:
        read = after_check.get()
        # Only the caller's single scrape or an opted-in bulk page may use the profile.
        bulk = isinstance(read, BulkAfterCheck)
        if (
            read is None
            # Nobody waits for this read any more: the person's browser is not opened for it.
            or reply_left()
            or not retry_on_block
            or current_job.get() != ("batch" if bulk else "scrape")
            or (glancing.get() and (not bulk or standing_in.get() is None))
            or (not bulk and standing_in.get() is not None)
            or not copies_allowed.get()
        ):
            return failed
        outcome = await read(url, options, failed.document, deadline)
        if outcome is None:
            return failed
        if outcome.warning == MET_CHECK:
            self.checks.remember(url, failed.document)
            record_refusal(failed.document)
        if outcome.document is None:
            return replace(failed, note=outcome)
        attempts = failed.document.diagnostics.attempts + outcome.document.diagnostics.attempts
        answered = outcome.document.model_copy(
            update={
                "diagnostics": outcome.document.diagnostics.model_copy(
                    update={"attempts": attempts}
                )
            }
        )
        # Its snapshot is the person's page and is not replayed or cached.
        return ScrapeResult(answered, replaced=failed.document)

    async def _recover_browser(
        self, result: ScrapeResult, options: ScrapeOptions, deadline: float
    ) -> ScrapeResult:
        document = result.document
        original_block = document.block.kind if document.block else None
        try:
            with reader_phase("browser_recovery", original_block):
                recovered = await self.challenge.recover(
                    document, options, deadline, keep_s=self.copies.reserve_for(document)
                )
        except Exception as error:
            egress = error if isinstance(error, EgressUnavailable) else None
            details = egress.diagnostics if egress else {}
            label = browser_error_label(error)
            log.warning(
                {
                    "operation": "diagnostic",
                    "event": "egress_unavailable" if egress else "browser_recovery_failed",
                    "reader_phase": "browser_recovery",
                    "host": urlsplit(document.url).hostname,
                    "route": egress.route if egress else None,
                    "cause": label,
                    "original_block": original_block,
                    "retained_original": True,
                    **details,
                }
            )
            preserved = with_failed_recovery(
                document,
                {
                    "recovery_failure_phase": str(details.get("inspection_phase", "attempt")),
                    "recovery_inspection_error_class": type(error).__name__,
                },
            )
            return replace(result, document=preserved, stop_recovery=True)
        if recovered is None:
            return result
        if recovered.retained_original:
            return replace(result, document=recovered.document)
        return ScrapeResult(recovered.document, snapshot=recovered.snapshot)
