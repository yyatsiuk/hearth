"""Guarded background browser recovery, returning the exact captured artifact."""

import asyncio
import hashlib
import json
import logging
import time
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from urllib.parse import urlsplit

from playwright.async_api import Browser, Error, Page, async_playwright
from websockets.exceptions import WebSocketException

from hearth.config import Settings, paths
from hearth.egress.bridge import ProxyBridge
from hearth.egress.browser_errors import browser_error_label
from hearth.egress.errors import EgressUnavailable
from hearth.egress.selection import resolve_route
from hearth.engine.browser.ad_hosts import listed_hosts
from hearth.engine.browser.diagrams import svg_labels
from hearth.engine.browser.settle import SettleResult, settle
from hearth.engine.browser.shots import capture_shots, render_shots
from hearth.engine.challenge.browser import (
    RecoveryBrowser,
    open_recovery_browser,
    persistent_key,
)
from hearth.engine.challenge.guard import NetworkGuard
from hearth.engine.challenge.quality import has_reading
from hearth.engine.challenge.teardown import FRESH_RESERVE_S, KEPT_RESERVE_S, close_within
from hearth.engine.detect.check_window import behind_check
from hearth.engine.detect.checks import CHECK_CLEARS_S
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.document.outside_text import with_outside_text
from hearth.engine.snapshot.page import PageSnapshot, capture
from hearth.models import Diagnostics, Document, ScrapeOptions
from hearth.ports import Gatekeeper
from hearth.reading.request_budget import RequestBudget, current_budget, request_deadline
from hearth.text.urls import normalize_url

log = logging.getLogger(__name__)

# All readable recovery rows in the November 20 study finished within 30.532 s, including
# the ordinary attempt and cleanup. Stop only on a still-visible, stable HTTP 403 check.
REPEATED_CHECK_LIMIT_S = 31.0
# How long a check that clears on its own is waited for (one bound with the user's browser).
RECOVERY_CHECK_S = CHECK_CLEARS_S


@dataclass(frozen=True)
class RecoveryRead:
    document: Document
    snapshot: PageSnapshot | None = None
    retained_original: bool = False


async def owned_page(attached: Browser, target_id: str) -> Page:
    for context in attached.contexts:
        for candidate in context.pages:
            session = await context.new_cdp_session(candidate)
            try:
                target = await session.send("Target.getTargetInfo")
                if target["targetInfo"]["targetId"] == target_id:
                    return candidate
            finally:
                await session.detach()
    raise RuntimeError("Owned recovery target disappeared")


async def settle_after_navigation(
    page: Page, guard: NetworkGuard, settings: Settings, deadline: float, options: ScrapeOptions
) -> SettleResult:
    started = time.monotonic()
    budget = current_budget.get()
    waits = settings.settle.model_copy(
        update={"challenge_max_s": min(settings.settle.challenge_max_s, RECOVERY_CHECK_S)}
    )

    def stop_on_check() -> bool:
        return (
            options.timeout_s is None
            and guard.response is not None
            and guard.response[0] == 403
            and budget is not None
            and budget.whole_read_active_s >= REPEATED_CHECK_LIMIT_S
        )

    while True:
        response = guard.response
        try:
            result = await settle(
                page,
                waits,
                deadline=request_deadline(deadline),
                wait_for=options.wait_for,
                mode=options.mode,
                stop_on_check=stop_on_check,
            )
            return replace(result, elapsed_ms=int((time.monotonic() - started) * 1000))
        except Error as error:
            # Four live Cloudflare cases reloaded 403 -> 200 while evaluate was pending.
            # Restart inspection only for that observed navigation, never a new request.
            if (
                not str(error).startswith("Page.evaluate: Execution context was destroyed")
                or guard.response is None
                or guard.response is response
                or guard.failure is not None
                or guard.settle_restarts >= 2
                or time.monotonic() >= request_deadline(deadline)
            ):
                raise
            guard.settle_restarts += 1


async def inspect_later(  # noqa: PLR0915 - ordered capture with response-identity checks
    browser: RecoveryBrowser,
    guard: NetworkGuard,
    url: str,
    settings: Settings,
    delay_s: float,
    deadline: float,
    options: ScrapeOptions,
) -> RecoveryRead:
    # Only Fetch/Page control runs during this wait: no Runtime.enable, JS evaluation,
    # service-worker register replacement or WebSocket constructor replacement.
    navigation = asyncio.create_task(guard.command("Page.navigate", {"url": url}))
    failed = asyncio.create_task(guard.failed.wait())
    try:
        guard.phase = "waiting_to_inspect"
        inspect_at = time.monotonic() + delay_s
        while time.monotonic() < inspect_at:
            if guard.failure:
                raise guard.failure
            await asyncio.sleep(0.1)
        guard.phase = "navigation_commit"
        await asyncio.wait((navigation, failed), return_when=asyncio.FIRST_COMPLETED)
        if guard.failure:
            raise guard.failure
        navigated = await navigation
        if navigated.get("errorText") or navigated.get("isDownload"):
            raise RuntimeError(
                f"Recovery navigation failed: {navigated.get('errorText') or 'download'}"
            )
        guard.phase = "attach"
        async with async_playwright() as playwright:
            attached = await playwright.chromium.connect_over_cdp(browser.endpoint)
            try:
                guard.phase = "select_target"
                page = await owned_page(attached, browser.target_id)
                if guard.response is None:
                    raise RuntimeError("No matching main document response for recovery")
                guard.phase = "final_admission"
                if not (await guard.gate.allows(page.url)).allowed:
                    raise PermissionError("Final recovery document refused")
                guard.phase = "settle"
                settled = await settle_after_navigation(page, guard, settings, deadline, options)
                response, response_url = guard.response, guard.response_url
                if response is None:
                    raise RuntimeError("Main response changed before capture")
                guard.phase = "capture"
                diagrams = await svg_labels(
                    page, page.url, max(1, (request_deadline(deadline) - time.monotonic()) * 250)
                )
                snapshot = await capture(
                    page,
                    url,
                    seen_visible=settled.visible_nodes,
                    observed_articles=settled.articles,
                    numbers=settled.numbers,
                    diagrams=diagrams,
                )
                if normalize_url(snapshot.final_url) != normalize_url(response_url):
                    raise RuntimeError("Capture no longer matches the admitted response")
                guard.phase = "capture_admission"
                if not (await guard.gate.allows(snapshot.final_url)).allowed:
                    raise PermissionError("Capture policy changed")
                if guard.response is not response or guard.response_url != response_url:
                    raise RuntimeError("Main response changed during capture")
                status, headers = response
                snapshot = replace(snapshot, http_status=status, headers=headers)
                guard.phase = "distill"
                document = await asyncio.to_thread(
                    from_snapshot, snapshot, options, settled.elapsed_ms - settled.scroll_ms
                )
                document = await asyncio.to_thread(behind_check, document, snapshot)
                document = await asyncio.to_thread(
                    with_outside_text, document, options, partial(from_snapshot, snapshot)
                )
                if options.screenshots:
                    shots = await capture_shots(
                        page, url, paths().home, (request_deadline(deadline) - time.monotonic()) / 2
                    )
                    document = document.model_copy(
                        update={"markdown": document.markdown + render_shots(shots)}
                    )
                return RecoveryRead(document, snapshot)
            finally:
                await attached.close()
    finally:
        navigation.cancel()
        failed.cancel()
        await asyncio.gather(navigation, failed, return_exceptions=True)


async def _stop_guard(pump: asyncio.Task[None], guard: NetworkGuard) -> None:
    pump.cancel()
    with suppress(asyncio.CancelledError):
        await pump
    await guard.close()


async def _kept_key(url: str, settings: Settings, gate: Gatekeeper) -> str | None:
    if settings.browser_recovery.profile == "fresh":
        return None
    route = await resolve_route(gate, url)
    identity = [route.name, route.proxy, route.identity]
    if route.credentials:
        identity.extend(
            [
                route.credentials.username.get_secret_value(),
                route.credentials.password.get_secret_value(),
            ]
        )
    # Only a digest enters the directory key, never proxy credentials or a page URL.
    route_key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return await persistent_key(urlsplit(url).hostname or "", route_key, settings.browser)


async def read_with_artifact(
    url: str,
    *,
    budget_s: float = 40,
    delay_s: float = 0,
    settings: Settings,
    gate: Gatekeeper,
    options: ScrapeOptions,
) -> RecoveryRead:
    started = time.monotonic()
    phase = "startup"
    guard = None
    browser = None
    parent = current_budget.get()
    bridge = ProxyBridge(gate)
    resources = AsyncExitStack()
    reserve = (
        KEPT_RESERVE_S if settings.browser_recovery.profile == "persistent" else FRESH_RESERVE_S
    )
    try:
        try:
            async with RequestBudget(
                budget_s, exclude_queue=bool(parent and parent.exclude_queue)
            ) as attempt:
                await resources.enter_async_context(bridge)
                admission = await gate.allows(url)
                if not admission.allowed or not admission.retry_on_block:
                    raise PermissionError("Host policy refused recovery")
                browser = await resources.enter_async_context(
                    open_recovery_browser(
                        bridge.proxy,
                        conceal_automation=True,
                        settings=settings.browser,
                        profile_key=await _kept_key(url, settings, gate),
                    )
                )
                guard = NetworkGuard(
                    browser,
                    gate,
                    bridge.proxy,
                    listed_hosts() if settings.ad_blocking.enabled else frozenset(),
                )
                pump = asyncio.create_task(guard.events())
                resources.push_async_callback(_stop_guard, pump, guard)
                await guard.install()
                phase = "navigation_and_inspection"
                result = await inspect_later(
                    browser, guard, url, settings, delay_s, attempt.deadline, options
                )
                bridge.check()
                if guard.failure:
                    raise guard.failure
                if has_reading(result.document):
                    browser.retain_profile()
        finally:
            # Tear down after the attempt timer exits, within the caller's cleanup reserve; a
            # close that takes longer goes on in the background (teardown.py).
            await close_within(resources, reserve)
        retry = guard.retry_after if guard else ""
        document = result.document
        return replace(
            result,
            document=document.model_copy(
                update={
                    "tier": "browser_recovery",
                    "meta": {
                        **document.meta,
                        **(guard.ad_block.meta() if guard else {}),
                        "retry_after": retry,
                        "recovery_profile": browser.lease.kind if browser.lease else "fresh",
                        "recovery_main_statuses": json.dumps(guard.main_statuses if guard else []),
                        "recovery_settle_restarts": str(guard.settle_restarts if guard else 0),
                    },
                    "diagnostics": document.diagnostics.model_copy(
                        update={
                            "total_ms": int((time.monotonic() - started) * 1000),
                            "warnings": (
                                *document.diagnostics.warnings,
                                "browser_recovery",
                            ),
                        }
                    ),
                }
            ),
        )
    except (OSError, ValueError, TimeoutError, RuntimeError, Error, WebSocketException) as error:
        failure = bridge.failure or (guard.failure if guard else None) or error
        if isinstance(failure, EgressUnavailable):
            failure.diagnostics.update(
                inspection_phase=guard.phase if guard else phase,
                attempt_ms=int((time.monotonic() - started) * 1000),
            )
            raise failure from None
        label = browser_error_label(failure)
        log.debug("Browser recovery failed (%s)", label)
        message = str(failure)
        for secret in (guard.proxy["username"], guard.proxy["password"]) if guard else ():
            message = message.replace(secret, "<redacted>")
        message = "".join(c for c in message if c.isprintable() or c in "\n\t")[:1500]
        status = (
            429
            if guard and guard.rate_limited
            else (guard.response[0] if guard and guard.response else None)
        )
        return RecoveryRead(
            Document(
                url=url,
                final_url=url,
                status="error",
                error=type(failure).__name__,
                http_status=status,
                meta={
                    "recovery_failure_phase": guard.phase if guard else phase,
                    "recovery_error_message_untrusted": message,
                    "recovery_inspection_error_class": type(error).__name__,
                    "recovery_main_statuses": json.dumps(guard.main_statuses if guard else []),
                    "recovery_settle_restarts": str(guard.settle_restarts if guard else 0),
                    "retry_after": guard.retry_after if guard else "",
                },
                diagnostics=Diagnostics(total_ms=int((time.monotonic() - started) * 1000)),
                fetched_at=datetime.now(UTC),
            )
        )
