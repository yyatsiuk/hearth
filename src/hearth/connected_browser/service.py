"""One connected profile, one explicit read, no automatic retries or content cache."""

import asyncio
import logging
import sqlite3
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from hearth.cleanup import finish_cleanup
from hearth.config import hearth_home
from hearth.config.connected_browser.catalog import (
    product_target,
    public_listing,
    public_product,
    public_shop,
    search_target,
)
from hearth.config.connected_browser.limits import ConnectedShop, ProductPages
from hearth.connected_browser import clicks, lease, presence, quota
from hearth.connected_browser.files import (
    MAX_FILE_BYTES,
    ArrivingFile,
    FileEvent,
    document_from_file,
)
from hearth.connected_browser.preferences import Preferences
from hearth.connected_browser.protocol import (
    Authorize,
    BuildReport,
    Capture,
    CaptureCandidate,
    CaptureReady,
    CheckClicked,
    Event,
    Failure,
    FilePart,
    FileReady,
    FileStart,
    Hello,
    Profile,
    SiteAccess,
)
from hearth.connected_browser.reader import document_from_capture
from hearth.connected_browser.status import ALLOW, configured_origins, connect_step
from hearth.connected_browser.updates import (
    FILTER_UPDATE,
    FILTER_UPDATE_BLOCK,
    ExtensionUpdate,
    staged_build,
)
from hearth.engine.detect.checks import CHECK_CLEARS_S, PASSABLE_KINDS
from hearth.models import BlockInfo, Document, ScrapeOptions, Status
from hearth.origin import normalize_connected_url, normalize_origin
from hearth.policy.gate import PolicyGate
from hearth.policy.host_pause import HostCooldown
from hearth.reading.journal import page_read
from hearth.reading.timing import timing_scope
from hearth.request_context import current_job

logger = logging.getLogger(__name__)
_CLOSE_GRACE_S = 2.0
# A clicked check that has not cleared by then is reported as it stands. The click and the
# reload it causes take a few seconds, longer than a check that clears on its own.
CLICK_CLEARS_S = 15.0
# Checks whose page can carry a Cloudflare Turnstile checkbox the extension may click.
CLICKABLE_KINDS = frozenset({"cloudflare_challenge", "waf_generic", "verification_widget"})

# What an automatic read follows: a login wall or a visitor check, each with its own list, or
# a product call's store search page the public reader could not read ("offers"), only for a
# shop in `[[connected_shops]]` that the user also listed in `[connected_offers_search]`,
# within its hourly allowance.
After = Literal["login", "check", "offers", "preferred"]


@dataclass(frozen=True)
class _Reviewed:
    final_url: str
    document: Document


@dataclass
class _Read:
    id: str
    url: str
    result: asyncio.Future[Capture | Failure | _Reviewed | HostCooldown | ArrivingFile]
    current_url: str
    options: ScrapeOptions
    deadline: float
    reviewed: _Reviewed | None = None
    lease: AsyncExitStack = field(default_factory=AsyncExitStack)
    authorization: asyncio.Lock = field(default_factory=asyncio.Lock)
    used: set[str] = field(default_factory=set)
    invalidated: bool = False
    automatic: bool = False
    any_site: bool = False
    after: After = "login"
    # Automatic reads stop at the short bound. A profile can opt in to a longer owner wait.
    check_watch: asyncio.Task[None] | None = None
    check_ended: bool = False
    offer_at: float | None = None
    retry_allowed: bool = True
    click: bool = False
    file: ArrivingFile | None = None  # Set once the address answered with a file.
    clicked_on: str = ""  # The site whose checkbox the extension clicked.

    async def close_lease(self) -> None:
        async with self.authorization:
            await self.lease.aclose()


def _check(document: Document) -> bool:
    """A page that is a check a person can pass, as the public reader detects it."""
    block = document.block
    return document.status == "blocked" and block is not None and block.kind in PASSABLE_KINDS


def _clickable(document: Document) -> bool:
    """A check whose page may carry the Cloudflare checkbox the extension can click."""
    block = document.block
    return document.status == "blocked" and block is not None and block.kind in CLICKABLE_KINDS


def _failure(url: str, reason: str, status: Status = "error") -> Document:
    return Document(
        url=url,
        final_url=url,
        status=status,
        error=reason,
        tier="connected_browser",
        fetched_at=datetime.now(UTC),
    )


def connected_timeout(url: str) -> Document:
    return _failure(url, "Connected browser: timeout")


class ConnectedBrowser:
    def __init__(self, gate: PolicyGate) -> None:
        self.gate = gate
        self._session: str | None = None
        self._resume: str | None = None
        self._activity_epoch = 0.0
        self._all_hosts = False
        self._announced: tuple[int, bool, int | None] | None = None
        self.preferences = Preferences()
        self.update = ExtensionUpdate()
        self._profile_startup: bool | None = None
        self._connected = False
        self._origins: tuple[str, ...] = ()
        self._suggested_sites: tuple[str, ...] | None = None
        self._last_poll = 0.0
        self._last_read = 0.0
        self._commands: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=8)
        self._read: _Read | None = None

    def status(self) -> dict[str, object]:
        connected = self._available()
        remaining = max(0, self._last_read + self._idle_s() - time.monotonic())
        report = self.update.report if connected else None
        return {
            "connected": connected,
            "worker_build": report.running if report else None,
            "manifest_build": report.manifest if report else None,
            "needs_resource_filter": connected and self.update.needs_resource_filter,
            "idle_expires_at": (datetime.now(UTC) + timedelta(seconds=remaining)).isoformat(
                timespec="seconds"
            )
            if connected and not self._kept()
            else None,
            "kept": connected and self._kept(),
            "profile_startup": self._profile_startup,
            "any_site_active": connected
            and self._any_site()
            and not self.update.needs_resource_filter,
            "origins": self._origins,
            "busy": self._read is not None,
        }

    def _available(self) -> bool:
        now = time.monotonic()
        return bool(
            self._session
            and self._connected
            and now - self._last_poll < 30
            and (self._kept() or self._read is not None or now - self._last_read < self._idle_s())
        )

    def _kept(self) -> bool:
        settings = self.gate.settings
        return (
            not self.gate.policy_error
            and self._profile_startup is not None
            and settings.keepalive_for(self._profile_startup)
        )

    def _idle_s(self) -> float:
        # Read on each use: the user can change `[connected_session] idle_minutes` while
        # a profile is connected, and the gate reloads config.toml when the file changes.
        return self.gate.settings.connected_session.idle_minutes * 60

    def connect(
        self, hello: Hello, *, resumable: bool = False, keepalive_profile: bool | None = None
    ) -> str:
        if self._session and time.monotonic() - self._last_poll < 30:
            # A killed native host cannot post /gone. Only its acknowledged lease may
            # replace this live slot; stale events still fail the IPC session check.
            if keepalive_profile is None or not hello.resume or hello.resume != self._resume:
                raise ValueError("One browser profile is already connected")
            self._send({"type": "disconnect", "reason": "transport"})
        # A new native port has a new IPC session, even when it resumes the same lease.
        # A delayed event or /gone from its predecessor must fail check_session.
        last = None
        if hello.resume:
            last = lease.recover(
                hello.resume, self._idle_s() if keepalive_profile is None else None
            )
            if not resumable or not hello.connected or (last is None and keepalive_profile is None):
                raise lease.Ended("Connection ended or idle limit expired")
        if last is not None:
            self._resume, self._activity_epoch = hello.resume, last
        elif resumable and hello.connected:
            token = uuid4().hex
            self._activity_epoch = lease.remember(token)
            self._resume = token
        else:
            lease.forget()
            self._resume = None
        self._finish(Failure(id=self._read.id, reason="disconnected") if self._read else None)
        self.preferences = Preferences()
        self.update = ExtensionUpdate()
        self._session = uuid4().hex
        self._suggested_sites = None
        self._connected, self._origins = hello.connected, hello.origins
        self._commands = asyncio.Queue(maxsize=8)
        self._announced = None
        self._all_hosts = False
        self._profile_startup = keepalive_profile
        self._last_poll = self._last_read = time.monotonic()
        if last is not None:
            self._last_read -= max(0.0, time.time() - self._activity_epoch)
        return self._session

    def _explicit_activity(self) -> None:
        self._last_read = time.monotonic()
        if self._resume:
            self._activity_epoch = lease.renew()

    def check_session(self, session: str) -> None:
        if session != self._session:
            raise ValueError("Browser connection ended")

    async def next_command(self, session: str, *, suggest_sites: bool = False) -> dict[str, object]:
        self.check_session(session)
        kept = self._kept()
        if not kept and not self._read and time.monotonic() - self._last_read >= self._idle_s():
            await self.close()
            return {"type": "disconnect", "reason": "idle"}
        self._last_poll = time.monotonic()
        if self._resume:
            expiry = int((self._activity_epoch + self._idle_s()) * 1000)
            protected = self._protected_rules()
            if (expiry, kept, protected) != self._announced:
                self._announced = (expiry, kept, protected)
                return {
                    "type": "session",
                    "resume": self._resume,
                    "expires": expiry,
                    "updates": True,
                    "resource_filter": True,
                    "keepalive": kept,
                    "protected_rules": protected,
                    "staged": staged_build(),
                }
            if not self._read and (build := self.update.next_build()):
                return {"type": "reload", "build": build}
        if suggest_sites and self._commands.empty():
            sites = configured_origins(self.gate.settings)
            if sites != self._suggested_sites:
                self._suggested_sites = sites
                return {"type": "configured_sites", "origins": sites}
        try:
            return await asyncio.wait_for(self._commands.get(), timeout=15)
        except TimeoutError:
            return {"type": "idle"}

    def _send(self, command: dict[str, object]) -> None:
        try:
            self._commands.put_nowait(command)
        except asyncio.QueueFull:
            self._connected = False
            if self._read:
                self._finish(Failure(id=self._read.id, reason="disconnected"))

    def _finish(self, result: Capture | Failure | None) -> None:
        if result and self._read and result.id == self._read.id:
            read = self._read
            # The tab closed after a check it was no longer worth watching: the reply is that
            # check, as when the read's own time ran out.
            if (
                read.check_ended
                and read.reviewed is not None
                and isinstance(result, Failure)
                and result.reason == "cancelled"
                and not read.result.done()
            ):
                read.result.set_result(read.reviewed)
                return
            if isinstance(result, Failure):
                self._read.invalidated = True
            if not self._read.result.done():
                self._read.result.set_result(result)

    def _protected_rules(self) -> int | None:
        mode = self.gate.settings.connected_any_site
        return mode.rule_count() if mode.enabled else None

    def _any_site(self) -> bool:
        return self._all_hosts and self.gate.settings.connected_any_site.enabled

    def _click_checks(self) -> bool:
        return self.gate.settings.connected_browser.click_checks

    def _protected(self, url: str) -> bool:
        mode = self.gate.settings.connected_any_site
        return mode.enabled and mode.protected(urlsplit(normalize_origin(url)).hostname or "")

    def _granted(self, url: str) -> bool:
        try:
            return (
                self._available()
                and not self._protected(url)
                and (self._any_site() or normalize_origin(url) in self._origins)
            )
        except ValueError:
            return False

    def _path_allowed(self, start: str, url: str) -> bool:
        settings = self.gate.settings
        if not settings.connected_limits:
            return True
        origin = normalize_origin(url)
        source = settings.connected_limit(normalize_origin(start))
        if source and origin != source.origin:
            if isinstance(source, ProductPages):
                if not self._any_site():
                    return False
            elif source.path_prefixes:
                return False
        entry = settings.connected_limit(origin)
        return (
            entry is None
            or (self._any_site() and isinstance(entry, ProductPages))
            or entry.permits(url)
        )

    def _listed(self, origin: str, after: After) -> bool:
        config = self.gate.settings
        if after == "offers":
            # Only a configured shop the user opted in for product-call searches, in either
            # access mode: the search runs in the user's account (docs/CONNECTED_BROWSER.md).
            return (
                isinstance(config.connected_limit(origin), ConnectedShop)
                and origin in config.connected_offers_search.origins
            )
        if config.connected_any_site.enabled:
            # Any unprotected origin, after a login wall, a preview or a visitor check alike.
            return self._any_site()
        if after == "preferred":
            return False  # Per-site grants only authorize retries after a public result.
        if after == "check":
            return (
                origin in config.connected_check_fallback.origins
                and config.connected_limit(origin) is not None
            )
        return origin in config.connected_browser.login_fallback_origins

    def _shop_navigation(self, read: _Read, url: str) -> bool:
        entry = self.gate.settings.connected_limit(normalize_origin(read.url))
        offers = read.after == "offers"
        if not isinstance(entry, ConnectedShop):
            return not offers
        if read.any_site and not offers:
            return True
        listing = search_target(entry.origin, entry.layout_name, read.url)
        if listing is None:
            return product_target(entry.origin, entry.layout_name, url) is not None
        # Only this search, an explicit one or a configured shop's for a product call, including
        # at navigation and final SPA capture.
        return (not read.automatic or offers) and search_target(
            entry.origin, entry.layout_name, url
        ) == listing

    def _permitted_origin(self, read: _Read, url: str) -> bool:
        return (
            read.any_site == self._any_site()
            and self._granted(url)
            and self._path_allowed(read.url, url)
            and self._shop_navigation(read, url)
            and (not read.automatic or self._automatic_target(read, url))
        )

    def _automatic_target(self, read: _Read, url: str) -> bool:
        if read.any_site and read.after != "offers":
            if read.after == "login":
                return normalize_connected_url(url) == read.url
            # A page behind a check may settle on its canonical address; it stays on its origin.
            return normalize_origin(url) == normalize_origin(read.url)
        origin = normalize_origin(url)
        return origin == normalize_origin(read.url) and self._listed(origin, read.after)

    def _access_changed(self, event: SiteAccess) -> None:
        if not event.all_hosts:
            self.preferences = Preferences()
        self._all_hosts = event.all_hosts
        if self._read and self._read.any_site and not self._any_site():
            self._finish(Failure(id=self._read.id, reason="origin_not_granted"))

    async def event(self, session: str, event: Event) -> None:
        self.check_session(session)
        if isinstance(event, Hello):
            if not event.connected:
                self.preferences = Preferences()
                self._resume = None
                lease.forget()
            self._connected, self._origins = event.connected, event.origins
            if self._read and not all(self._granted(url) for url in self._read.used):
                self._finish(Failure(id=self._read.id, reason="origin_not_granted"))
        elif isinstance(event, SiteAccess):
            self._access_changed(event)
        elif isinstance(event, Profile):
            previous = self._kept()
            self._profile_startup = event.startup
            if previous != self._kept() and self._commands.empty():
                self._send({"type": "idle"})  # Wake a poll made before the preference arrived.
            await asyncio.to_thread(
                presence.record, "ready" if event.startup else "install_startup"
            )
        elif isinstance(event, BuildReport):
            self.update.observe(event)
        elif self._read and self._read.id == event.id:
            await self._read_event(self._read, event)

    async def _read_event(
        self,
        read: _Read,
        event: Authorize
        | Capture
        | Failure
        | CaptureCandidate
        | CaptureReady
        | CheckClicked
        | FileEvent,
    ) -> None:
        if isinstance(event, Authorize):
            async with read.authorization:
                await self._authorize(event, read)
        elif isinstance(event, CaptureCandidate):
            await self._review_capture(read, event)
        elif isinstance(event, CaptureReady):
            if read.reviewed and not read.result.done():
                read.result.set_result(read.reviewed)
        elif isinstance(event, CheckClicked):
            read.clicked_on = urlsplit(read.current_url).hostname or ""
        elif isinstance(event, (FileStart, FilePart, FileReady)):
            self._file_event(read, event)
        else:
            self._finish(event)

    def _file_event(self, read: _Read, event: FileEvent) -> None:
        if read.result.done():
            return
        if isinstance(event, FileStart) and read.file is None:
            if self._permitted_origin(read, event.final_url):
                read.file = ArrivingFile(event)
            else:
                self._finish(Failure(id=read.id, reason="origin_not_granted"))
            return
        file = read.file
        outcome = file.take(event) if file else "capture_failed"
        if file and outcome == "whole":
            read.result.set_result(file)
        elif outcome in ("too_large", "capture_failed"):
            self._finish(Failure(id=read.id, reason=outcome))

    async def _review_capture(self, read: _Read, event: CaptureCandidate) -> None:
        if read.result.done():
            return
        capture = event.capture
        try:
            document = await self._document(read, capture, read.options)
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            self._finish(Failure(id=read.id, reason="capture_failed"))
            return
        if self._read is not read or read.result.done():
            return
        read.reviewed = _Reviewed(capture.final_url, document)
        check = _check(document)
        # The person's own Chrome is the one browser a Cloudflare checkbox can pass; the
        # extension clicks it there when the setting allows (docs/DESIGN.md section 5).
        click = self._click_checks() and _clickable(document)
        # The extension owns this preference. Only a deliberate single-page read can
        # offer the original address, once, within its existing capture deadline.
        if (
            check
            and event.owner_check
            and not read.automatic
            and read.retry_allowed
            and read.check_watch is None
            and document.block
            and document.block.kind == "cloudflare_challenge"
            and normalize_origin(capture.final_url) == normalize_origin(read.url)
        ):
            # The site may reload its interstitial during the grace period. The
            # extension drops owner_check once it has presented the offer.
            now = asyncio.get_running_loop().time()
            if read.offer_at is None:
                read.offer_at = now + CHECK_CLEARS_S
            read.click = click
            self._send(
                {
                    "type": "capture_review",
                    "id": read.id,
                    "wait": True,
                    "offer_after_ms": max(0, round((read.offer_at - now) * 1000)),
                    **({"click": True} if click else {}),
                }
            )
            return
        wait = (check or click) and read.offer_at is None
        read.click = click and wait
        self._send(
            {
                "type": "capture_review",
                "id": read.id,
                "wait": wait,
                **({"click": True} if read.click else {}),
            }
        )
        if wait and read.check_watch is None:
            read.check_watch = asyncio.create_task(self._end_check(read))

    async def _end_check(self, read: _Read) -> None:
        """Stop watching a check once checks would have cleared (engine/detect/checks.py).

        Nothing presses a check, so the tab used to watch it until the read's own time ran
        out: 26.7 s for a Broadway Direct page after its public refusal (2026-11-26). A
        clicked check gets longer: the click and the reload it causes take a few seconds.
        """
        await asyncio.sleep(CLICK_CLEARS_S if read.click else CHECK_CLEARS_S)
        reviewed = read.reviewed
        if (
            self._read is read
            and not read.result.done()
            and read.file is None  # The check cleared, and a file is arriving.
            and reviewed
            and (_check(reviewed.document) or (read.click and _clickable(reviewed.document)))
        ):
            read.check_ended = True
            self._send({"type": "cancel", "id": read.id})

    def invalid_event(self) -> None:
        if self._read:
            self._finish(Failure(id=self._read.id, reason="capture_failed"))

    async def _authorize(self, event: Authorize, read: _Read) -> None:
        allowed = False
        # A main-frame redirect ends the previous document's capacity lease.
        await finish_cleanup(read.lease.aclose())
        async with AsyncExitStack() as lease:
            if self._permitted_origin(read, event.url) and not read.result.done():
                admission_task = asyncio.create_task(
                    lease.enter_async_context(
                        self.gate.slot(event.url, connected=True, deadline=read.deadline)
                    )
                )
                try:
                    await asyncio.wait(
                        (admission_task, read.result), return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    # The pending stack must outlive the task that can add a slot to it.
                    admission_task.cancel()
                    await asyncio.gather(admission_task, return_exceptions=True)
                if not read.result.done():
                    try:
                        admission = admission_task.result()
                    except HostCooldown as pause:
                        read.result.set_result(pause)
                    else:
                        allowed = (
                            admission.allowed
                            and (
                                (not read.automatic and read.offer_at is None)
                                or admission.retry_on_block
                            )
                            and self._permitted_origin(read, event.url)
                        )
            if allowed:
                read.lease = lease.pop_all()
                read.used.add(event.url)
                read.current_url = event.url
        self._send(
            # Older workers require allowed=true. They must stop before their first navigation.
            {
                "type": "decision",
                "id": event.id,
                "request": event.request,
                "allow_filtered": allowed,
            }
        )

    def _access_error(self, url: str) -> Document | None:
        if self.update.needs_resource_filter:
            return _failure(url, FILTER_UPDATE, "blocked").model_copy(
                update={"block": FILTER_UPDATE_BLOCK}
            )
        if self._protected(url):
            return _failure(url, "Protected host excluded from connected reads", "blocked")
        if self._granted(url):
            return None
        return _failure(url, f"{normalize_origin(url)} is not allowed. {ALLOW}", "blocked")

    def _ask_the_person(self, url: str) -> None:
        """The window shows the site an agent asked for, with a button that allows it. Older
        workers ignore the message. An agent that keeps asking must not fill the queue."""
        if self._commands.qsize() < self._commands.maxsize // 2:
            self._send({"type": "not_allowed", "origin": normalize_origin(url)})

    async def _preflight(
        self, url: str, options: ScrapeOptions, automatic: bool, after: After
    ) -> Document | None:
        if options.screenshots or options.wait_for:
            return _failure(
                url,
                "Connected reads do not support screenshots or wait_for",
                "unsupported",
            )
        if not self._available():
            return _failure(url, connect_step())
        if refused := self._access_error(url):
            if not automatic and (refused.error or "").endswith(ALLOW):
                self._ask_the_person(url)
            return refused
        admission = await self.gate.allows_connected(url)
        if not admission.allowed or (
            automatic
            and (not admission.retry_on_block or not self._listed(normalize_origin(url), after))
        ):
            return _failure(url, admission.reason or "Host policy refused this read", "blocked")
        if self.update.reloading or self._read or not self._granted(url):
            return _failure(
                url, "Connected browser became unavailable or busy; retry when connected"
            )
        return (
            None
            if self._path_allowed(url, url)
            else _failure(url, "URL is outside the configured connected path limit", "blocked")
        )

    async def _limit_warning(self, url: str) -> str | None:
        entry = self.gate.settings.connected_limit(normalize_origin(url))
        mode = self.gate.settings.connected_any_site
        if entry is None and not mode.enabled:
            return None
        limit = entry.automatic_reads_per_hour if entry else mode.per_origin_per_hour
        if mode.enabled:
            limit = min(limit, mode.per_origin_per_hour)
        try:
            return await asyncio.to_thread(
                quota.reserve_attempt,
                hearth_home() / "connected-reads.sqlite3",
                normalize_origin(url),
                limit,
                mode.total_per_hour if mode.enabled else None,
            )
        except (OSError, sqlite3.Error) as exc:
            logger.warning("Connected read accounting unavailable: %s", type(exc).__name__)
            return quota.UNAVAILABLE

    async def scrape(
        self, url: str, options: ScrapeOptions, *, automatic: bool = False, after: After = "login"
    ) -> Document:
        """One read; an automatic one (`after` a login wall or a visitor check) stays on an
        origin of that list and counts against the origin's hourly ceiling."""
        with page_read(url) as page:
            return page.returned(await self._scrape(url, options, automatic, after))

    async def _scrape(
        self, url: str, options: ScrapeOptions, automatic: bool, after: After
    ) -> Document:
        try:
            normalized = normalize_connected_url(url)
            entry = self.gate.settings.connected_limit(normalize_origin(normalized))
            if isinstance(entry, ProductPages) and not self._any_site():
                # Match caller-supplied bytes before Chrome normalizes the URL. Dispatch
                # only the catalog's rebuilt product link or explicit search.
                target = entry.target(url)
                if target is None or (
                    automatic
                    and after != "offers"
                    and not product_target(entry.origin, entry.layout_name, url)
                ):
                    return _failure(url, "URL is outside the connected product rule", "blocked")
                normalized = target
            url = normalized
        except ValueError:
            return _failure(url, "Connected browser requires an absolute HTTP(S) URL")
        deadline = asyncio.get_running_loop().time() + options.budget_s
        if refused := await self._preflight(url, options, automatic, after):
            return refused
        read = _Read(
            uuid4().hex,
            url,
            asyncio.get_running_loop().create_future(),
            url,
            options,
            deadline,
            automatic=automatic,
            any_site=self._any_site(),
            after=after,
        )
        read.used.add(url)
        self._read = read
        session = self._session
        opened = False
        try:
            if not automatic:
                self._explicit_activity()
            async with asyncio.timeout(options.budget_s + _CLOSE_GRACE_S):
                document = await self._dispatch(read)
            opened = document.status not in {"blocked", "error"}
            return document
        except TimeoutError:
            return _failure(url, "Connected browser timed out; the page was not retried")
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            return _failure(url, "Connected browser returned an invalid or unsupported capture")
        finally:
            if read.check_watch is not None:
                read.check_watch.cancel()
            try:
                await finish_cleanup(read.close_lease())
            finally:
                if self._read is read:
                    self._read = None
                if not automatic and self._session == session:
                    self._explicit_activity()
                if read.clicked_on:
                    await self._count_click(read.clicked_on, opened)

    async def _count_click(self, site: str, opened: bool) -> None:
        path = hearth_home() / clicks.FILE
        try:
            await asyncio.to_thread(clicks.record, path, site, opened=opened)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("A click on a check was not counted: %s", type(exc).__name__)

    async def _dispatch(self, read: _Read) -> Document:
        timeout_ms = int(read.options.budget_s * 1000)
        timing = timing_scope.get()
        if (
            not read.automatic
            and current_job.get() == "scrape"
            and timing is not None
            and timing.call_deadline is not None
        ):
            # The extension closes its tab before replying. Host admission and Chrome use
            # the same capture deadline, leaving at least half of a short call for the read.
            now = asyncio.get_running_loop().time()
            left = max(0.0, timing.call_deadline - now)
            close_s = min(_CLOSE_GRACE_S, left / 2)
            read.deadline = min(read.deadline, timing.call_deadline - close_s)
            timeout_ms = int((read.deadline - now) * 1000)
        if pause := self.gate.cooldown_past(read.url, read.deadline):
            return pause.document(read.url).model_copy(update={"tier": "connected_browser"})
        if read.automatic and (warning := await self._limit_warning(read.url)):
            return _failure(read.url, warning, "blocked")
        if read.invalidated or not self._permitted_origin(read, read.url):
            return _failure(read.url, "Connected permission changed before dispatch", "blocked")
        if timeout_ms < 1:
            return connected_timeout(read.url)
        return await self._capture(read, timeout_ms)

    async def _capture(self, read: _Read, timeout_ms: int) -> Document:
        if self._announced and self._announced[2] != self._protected_rules():
            # A poll that waits since before the setting changed would hand over the read
            # first, and Chrome would refuse it. Woken, the next poll tells Chrome the change.
            self._send({"type": "idle"})
        self._send(
            {
                "type": "read",
                "resource_policy": self.gate.settings.connected_any_site.resource_policy(),
                "frame_errors": True,
                # Older extensions ignore this; newer ones send the request record only if asked.
                "trace": True,
                **({} if read.automatic else {"owner_check": True}),
                **({"click_check": True, "click_report": True} if self._click_checks() else {}),
                "id": read.id,
                "url": read.url,
                **({"any_site": True} if read.any_site else {}),
                # Older extensions ignore this and refuse a file; newer ones send it only if asked.
                # A site preferred for its pages may give its files to anyone, and the public
                # reader keeps them, finds their rows and makes pictures of their pages.
                **({} if read.after == "preferred" else {"files": {"max_bytes": MAX_FILE_BYTES}}),
                "timeout_ms": timeout_ms,
            }
        )
        try:
            result = await read.result
            if isinstance(result, (HostCooldown, Failure)):
                return self._failure_document(read, result)
            if isinstance(result, ArrivingFile):
                return await self._file_document(read, result)
            if isinstance(result, _Reviewed):
                # Only release the reviewed document after the tab has closed.
                return await self._capture_refusal(read, result.final_url) or result.document
            return await self._document(read, result, read.options)
        finally:
            self._send({"type": "cancel", "id": read.id})

    def _failure_document(self, read: _Read, result: Failure | HostCooldown) -> Document:
        url = read.url
        if isinstance(result, HostCooldown):
            return result.document(url).model_copy(update={"tier": "connected_browser"})
        if result.reason == "policy_denied":
            return _failure(
                url,
                "Connected browser: policy_denied. If Hearth was updated, run hearth browser "
                "install and reload the extension in chrome://extensions.",
                "blocked",
            )
        if result.reason == "rate_limited":
            self.gate.record_cooldown(
                read.current_url, result.retry_after, http_status=result.http_status
            )
            return _failure(url, "Connected browser received a rate limit", "blocked").model_copy(
                update={
                    "http_status": result.http_status,
                    "final_url": read.current_url,
                    "block": BlockInfo(
                        kind="rate_limited",
                        evidence="HTTP 429 or Retry-After",
                        suggestion="Wait before retrying.",
                    ),
                    "meta": {"retry_after": result.retry_after or ""},
                }
            )
        if result.reason == "too_large" and read.file is not None:
            return _failure(url, read.file.too_large, "unsupported")
        status: Status = "blocked" if result.reason == "origin_not_granted" else "error"
        return _failure(url, f"Connected browser: {result.reason}", status)

    async def _file_document(self, read: _Read, file: ArrivingFile) -> Document:
        if refused := await self._arrival_refusal(read, file.start):
            return refused
        document = await asyncio.to_thread(
            document_from_file, file, read.deadline, read.options.first_page
        )
        return (
            await self._capture_refusal(read, file.start.final_url)
            or document
            or _failure(read.url, "Connected browser: unsupported_document")
        )

    async def _arrival_refusal(self, read: _Read, capture: Capture | FileStart) -> Document | None:
        """The host rules for what Chrome sent, a page or a file, before any of it is read."""
        if capture.url != read.url or not self._permitted_origin(read, capture.final_url):
            return _failure(read.url, "Final document is outside the site grant", "blocked")
        for url in (read.url, capture.final_url):
            admission = await self.gate.allows_connected(url)
            read.retry_allowed &= admission.retry_on_block
            if not admission.allowed or (read.automatic and not admission.retry_on_block):
                return _failure(
                    read.url, admission.reason or "Host policy refused capture", "blocked"
                )
        self.gate.record_cooldown(
            capture.final_url, capture.headers.get("retry-after"), http_status=capture.http_status
        )
        return None

    async def _document(self, read: _Read, capture: Capture, options: ScrapeOptions) -> Document:
        if refused := await self._arrival_refusal(read, capture):
            return refused
        entry = self.gate.settings.connected_limit(normalize_origin(read.url))
        listing = (
            entry.layout_name
            if isinstance(entry, ConnectedShop)
            and search_target(entry.origin, entry.layout_name, read.url)
            else None
        )
        product = isinstance(entry, ProductPages) and listing is None
        if read.any_site:
            layout = public_shop(capture.final_url)
            product = bool(layout and public_product(capture.final_url, layout))
            listing = layout if layout and public_listing(capture.final_url, layout) else None
        document = await asyncio.to_thread(
            document_from_capture,
            capture,
            options,
            product_page=product,
            listing=listing,
        )
        return await self._capture_refusal(read, capture.final_url) or document

    async def _capture_refusal(self, read: _Read, final_url: str) -> Document | None:
        # Extraction and tab cleanup can overlap a disconnect or grant removal.
        if (
            self._read is not read
            or read.invalidated
            or not all(self._permitted_origin(read, url) for url in (read.url, final_url))
        ):
            return _failure(read.url, "Site grant was removed during extraction", "blocked")
        for url in (read.url, final_url):
            admission = await self.gate.allows_connected(url)
            if not admission.allowed or (read.automatic and not admission.retry_on_block):
                return _failure(
                    read.url, admission.reason or "Host policy refused capture", "blocked"
                )
        if read.invalidated or not self._permitted_origin(read, final_url):
            return _failure(read.url, "Connected permission changed during extraction", "blocked")
        return None

    async def close(self, *, transport_lost: bool = False) -> None:
        if not transport_lost:
            lease.forget()
        self._resume = None
        self._connected = False
        self._origins = ()
        self._session = None
        self.preferences = Preferences()
        read = self._read
        if read:
            self._finish(Failure(id=read.id, reason="disconnected"))
        # Wake the old poll before cleanup yields and another profile can connect.
        self._send(
            {"type": "disconnect", "reason": "transport"}
            if transport_lost
            else {"type": "disconnect"}
        )
        if read:
            await finish_cleanup(read.close_lease())
