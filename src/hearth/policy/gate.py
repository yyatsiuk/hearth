"""URL admission and shared, per-host pacing. No network request bypasses admission."""

import asyncio
import ipaddress
import logging
import random as random_module
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlsplit

from hearth.config import HostPolicy, PolicyError, Settings
from hearth.policy.host_order import Waiter, goes_later
from hearth.policy.host_pause import HostCooldown
from hearth.policy.throttle import AdaptiveThrottle
from hearth.ports import Admission, DispatchLease
from hearth.reading.timing import host_wait_deadline
from hearth.request_context import (
    copy_excluded_hosts,
    current_job,
    discovery_file,
    host_place,
    optional,
    urgent,
)
from hearth.text.urls import normalize_url

logger = logging.getLogger(__name__)
_random = random_module.SystemRandom().random
type _Answer = tuple[float | None, asyncio.Future[tuple[str, ...]]]
type Resolver = Callable[[str], Awaitable[tuple[str, ...]]]
PRIVATE_ADDRESS_GUIDANCE = (
    "For a trusted local target, enable policy_defaults.allow_private_hosts in config.toml."
)
# A page load checks the same few hosts hundreds of times within a second or two. Reusing an
# answer this briefly is far below Chrome's own 60 s host cache, so the browser's connection
# can be no fresher than our check was before; connected addresses are still verified.
_ANSWER_REUSE_S = 5.0
_ANSWER_LIMIT = 512


async def resolve_host(host: str) -> tuple[str, ...]:
    answers = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return tuple(dict.fromkeys(str(answer[4][0]) for answer in answers))


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _matches(host: str, rule_host: str) -> bool:
    return host == rule_host or host.endswith("." + rule_host)


def _fallback_verdict(admission: Admission) -> Admission:
    if admission.allowed and (not admission.retry_on_block or not admission.fallback):
        return admission.model_copy(
            update={"allowed": False, "reason": "Fallback denied by host policy"}
        )
    return admission


@dataclass(eq=False, slots=True)
class _Dispatch:
    """One network request's hold on its host, from admission to release."""

    clock: asyncio.TimerHandle | None = None
    sent: bool = False
    silent: bool = False  # No reply within silent_after_s.
    lent: bool = False  # Its place is free for another request.


_dispatch_token: ContextVar[_Dispatch | None] = ContextVar("hearth_dispatch", default=None)


class PolicyGate:
    """Mutable scheduling resources are private; admissions and settings are values."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        resolver: Resolver = resolve_host,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random: Callable[[], float] = _random,
    ) -> None:
        self.settings = settings or Settings()
        self._resolver, self._clock, self._sleep, self._random = resolver, clock, sleep, random
        self._answers: dict[str, _Answer] = {}
        self._conditions: dict[str, asyncio.Condition] = {}
        self._waiting: dict[str, set[asyncio.Timeout]] = {}
        # Requests holding a place, and silent ones whose place is lent out, by host.
        self._active: dict[str, int] = {}
        self._lent: dict[str, int] = {}
        self._pending_dispatch: dict[str, _Dispatch] = {}
        # Requests waiting to start, by host: who goes first (host_order.py).
        self._queued: dict[str, list[Waiter]] = {}
        # Told of a host whose places are all taken while a request waits for one.
        self.on_full_host: Callable[[str], None] | None = None
        self.policy_error: str | None = None
        self._reload_lock = asyncio.Lock()
        self._last_start: dict[str, float] = {}
        self._crawl_delays: dict[str, float] = {}
        self._service_delays: dict[str, float] = {}
        self._throttle = AdaptiveThrottle(
            max_concurrency=self.settings.crawl.max_host_concurrency,
            min_interval_s=self.settings.crawl.min_host_interval_s,
        )
        defaults = self.settings.policy_defaults
        if min(defaults.default_min_interval_s, defaults.default_jitter_s) < 0:
            raise ValueError("Policy intervals must be non-negative")
        if defaults.default_max_concurrency < 1:
            raise ValueError("Policy concurrency must be positive")
        for rule in self.settings.policy:
            if rule.min_interval_s is not None and rule.min_interval_s < 0:
                raise ValueError("Policy intervals must be non-negative")
            if rule.max_concurrency is not None and rule.max_concurrency < 1:
                raise ValueError("Policy concurrency must be positive")

    def _rule(self, host: str) -> HostPolicy | None:
        matches = [r for r in self.settings.policy if _matches(host, r.host.lower().rstrip("."))]
        home = max(matches, key=lambda r: len(r.host), default=None)
        machine = tuple(
            r
            for r in self.settings.machine_policy.rules
            if _matches(host, r.host.lower().rstrip("."))
        )
        rules = machine + ((home,) if home else ())
        if not rules:
            return None
        denied = tuple(
            r
            for r in rules
            if r.deny
            or any(
                _matches(host, f"{sub}.{r.host}".lower().rstrip(".")) for sub in r.deny_subdomains
            )
        )
        defaults = self.settings.policy_defaults
        home_interval = home.min_interval_s if home else None
        home_limit = home.max_concurrency if home else None
        intervals = [
            home_interval if home_interval is not None else defaults.default_min_interval_s
        ]
        limits = [home_limit if home_limit is not None else defaults.default_max_concurrency]
        intervals.extend(r.min_interval_s for r in machine if r.min_interval_s is not None)
        limits.extend(r.max_concurrency for r in machine if r.max_concurrency is not None)
        pins = {rule.egress for rule in machine if rule.egress is not None}
        conflict = len(pins) > 1
        return HostPolicy(
            host=host,
            deny=bool(denied) or conflict,
            min_interval_s=max(intervals) if intervals else None,
            max_concurrency=min(limits) if limits else None,
            retry_on_block=all(r.retry_on_block for r in rules),
            fallback=all(r.fallback for r in rules),
            connected_browser=all(r.connected_browser for r in rules),
            egress=next(iter(pins)) if len(pins) == 1 else home.egress if home else None,
            note="Conflicting machine egress routes"
            if conflict
            else next((r.note for r in denied if r.note), None),
        )

    def _policy_current(self) -> bool:
        # Unchanged policy needs neither the lock nor a thread hop. Every browser subresource
        # is admitted through here twice, and serializing those checks behind one lock held
        # script-heavy pages' requests ~40 ms each. Comparing two file stamps takes
        # microseconds; any change, error or unreadable stamp still reloads under the lock.
        try:
            return self.policy_error is None and not self.settings.policy_files_changed()
        except (OSError, ValueError):
            return False

    async def refresh_policy(self) -> bool:
        if self._policy_current():
            return True
        async with self._reload_lock:
            return await self._refresh_policy()

    async def _refresh_policy(self) -> bool:
        try:
            if self.policy_error is not None or await asyncio.to_thread(
                self.settings.policy_files_changed
            ):
                self.settings = await asyncio.to_thread(self.settings.reload_policy)
                self._throttle.configure(
                    max_concurrency=self.settings.crawl.max_host_concurrency,
                    min_interval_s=self.settings.crawl.min_host_interval_s,
                )
            self.policy_error = None
            return True
        except (PolicyError, OSError, ValueError):
            # Paths and policy values belong in local diagnostics, never in page output.
            self.policy_error = (
                "Policy unavailable or invalid; repair the policy files before retrying."
            )
            logger.warning({"operation": "diagnostic", "event": "policy_reload_refused"})
            return False

    def address_allowed(self, ip: str) -> bool:
        try:
            # This synchronous connected-IP guard cannot read files on the event loop.
            # Refuse changed policy; the next async admission reloads it before any fetch.
            if self.policy_error or self.settings.policy_files_changed():
                return False
            # CDP wraps IPv6 in brackets; interface zone IDs do not change its address class.
            public = _public(ip.split("%", 1)[0].strip("[]"))
        except (OSError, ValueError):
            return False
        return public or self.settings.policy_defaults.allow_private_hosts

    async def admit_host(self, host: str) -> Admission:
        """Apply current policy to a normalized host without resolving a new connection."""
        if host.removeprefix("www.") in copy_excluded_hosts.get():
            return Admission(allowed=False, reason="Public copy points back to the refused host")
        if not await self.refresh_policy():
            return Admission(allowed=False, reason=self.policy_error, retry_on_block=False)
        rule = self._rule(host)
        return Admission(
            allowed=not (rule and rule.deny),
            reason=(rule.note or "Denied by host policy") if rule and rule.deny else None,
            retry_on_block=rule.retry_on_block if rule else True,
            fallback=rule.fallback if rule else True,
            egress=(rule.egress if rule else None)
            or str(getattr(self.settings.routing, current_job.get())),
        )

    async def allows(self, url: str) -> Admission:
        try:
            host = urlsplit(normalize_url(url)).hostname
        except (ValueError, UnicodeError) as exc:
            return Admission(allowed=False, reason=str(exc))
        assert host is not None
        admission = await self.admit_host(host)
        if not admission.allowed or self.settings.policy_defaults.allow_private_hosts:
            return admission
        try:
            try:
                ipaddress.ip_address(host)
                addresses: tuple[str, ...] = (host,)
            except ValueError:
                addresses = await self._recent_addresses(host)
        except (OSError, ValueError) as exc:
            # Routine for ad and tracker hosts a resolver blocks: one page can ask for dozens.
            # A page's own DNS failure reaches the caller in the refusal below.
            logger.debug(
                {
                    "operation": "diagnostic",
                    "event": "dns_failed",
                    "host": host,
                    "reason": type(exc).__name__,
                }
            )
            addresses = ()
        admission = await self.admit_host(host)
        if not admission.allowed:
            return admission
        if not addresses:
            return admission.model_copy(
                update={
                    "allowed": False,
                    "reason": f"DNS resolution failed for {host}",
                    "dns_unavailable": True,
                }
            )
        if not all(self.address_allowed(address) for address in addresses):
            return admission.model_copy(
                update={"allowed": False, "reason": "Private or non-public network address refused"}
            )
        return admission

    async def allows_connected(self, url: str) -> Admission:
        """Document policy for an explicit grant; the user's browser owns DNS and routing."""
        try:
            # Connected URLs arrive ASCII-normalized at the browser boundary; do not
            # reinterpret an IDNA-2008 browser host with the public reader's IDNA codec.
            if not (urlsplit(url).hostname or "").isascii():
                raise ValueError("Expected an ASCII-normalized browser host")
            host = urlsplit(normalize_url(url)).hostname
        except ValueError:
            return Admission(allowed=False, reason="Invalid connected-browser URL")
        assert host is not None
        admission = await self.admit_host(host)
        rule = self._rule(host)
        if admission.allowed and (rule and not rule.connected_browser):
            return admission.model_copy(
                update={"allowed": False, "reason": "Connected browser denied by host policy"}
            )
        # The extension cannot enforce Hearth's proxy pins on an existing browser profile.
        if admission.allowed and (admission.egress != "direct" or (rule and rule.egress)):
            return admission.model_copy(
                update={
                    "allowed": False,
                    "reason": "Connected browser cannot enforce egress policy",
                }
            )
        return admission

    def _same_answer(self, host: str, checked: _Answer | None) -> bool:
        if checked is None:
            return True  # Connected reads and admitted IP literals did not use the DNS cache.
        stamp, _ = checked
        return checked is self._answers.get(host) and (
            stamp is None or time.monotonic() - stamp < _ANSWER_REUSE_S
        )

    async def _recent_addresses(self, host: str) -> tuple[str, ...]:
        """One lookup serves concurrent and closely following checks of the same host."""
        now = time.monotonic()
        entry = self._answers.get(host)
        if entry is None or (entry[0] is not None and now - entry[0] >= _ANSWER_REUSE_S):
            if len(self._answers) >= _ANSWER_LIMIT:
                self._answers = {
                    name: kept
                    for name, kept in self._answers.items()
                    if kept[0] is None or now - kept[0] < _ANSWER_REUSE_S
                }
            # In a context of its own: the kept answer would otherwise keep the first asker's,
            # and with it all that call remembered (6 to 10 MB a call, 2026-12-22).
            entry = (None, Context().run(asyncio.ensure_future, self._resolver(host)))
            self._answers[host] = entry
            entry[1].add_done_callback(lambda lookup: self._answered(host, lookup))
        # Shielded: one cancelled caller must not cancel the lookup other checks are sharing.
        return await asyncio.shield(entry[1])

    def _answered(self, host: str, lookup: asyncio.Future[tuple[str, ...]]) -> None:
        entry = self._answers.get(host)
        if entry is None or entry[1] is not lookup:
            return
        if lookup.cancelled() or lookup.exception() is not None:
            # A failed lookup is not an answer; the next check resolves again.
            del self._answers[host]
        else:
            self._answers[host] = (time.monotonic(), lookup)

    async def allows_fallback(self, url: str) -> Admission:
        admission = _fallback_verdict(await self.allows(url))
        if not admission.allowed:
            return admission
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        try:
            try:
                ipaddress.ip_address(host)
                addresses: tuple[str, ...] = (host,)
            except ValueError:
                addresses = await self._resolver(host)
            # A local-scrape opt-in never authorizes disclosure to an external provider.
            if addresses and all(_public(address) for address in addresses):
                return _fallback_verdict(await self.admit_host(host))
        except (OSError, ValueError):
            logger.warning({"operation": "diagnostic", "event": "fallback_dns_refused"})
        return admission.model_copy(
            update={"allowed": False, "reason": "Fallback requires a public network address"}
        )

    def cooldown_past(
        self, url: str, deadline: float, *, server_only: bool = False
    ) -> HostCooldown | None:
        """After admission, before a network read: can it start by the loop deadline?"""
        address = normalize_url(url, keep_query=True)
        host = urlsplit(address).hostname
        assert host is not None
        return self._cooldown_past(host, address, deadline, server_only=server_only)

    def _cooldown_past(
        self, host: str, address: str, deadline: float | None, *, server_only: bool = False
    ) -> HostCooldown | None:
        now = self._clock()
        ready, paused_address = self._throttle.pause(
            host, address, now=now, server_only=server_only
        )
        remaining = ready - now
        # The scheduler clock may be injected. Compare durations, not clock origins.
        if (
            remaining > 0
            and deadline is not None
            and remaining >= deadline - asyncio.get_running_loop().time()
        ):
            return HostCooldown(host, remaining, address=paused_address)
        return None

    def pause_remaining(self, url: str) -> float:
        """Seconds a server's own Retry-After still holds this address or its host; 0 if none."""
        address = normalize_url(url, keep_query=True)
        host = urlsplit(address).hostname
        assert host is not None
        now = self._clock()
        ready, _ = self._throttle.pause(host, address, now=now, server_only=True)
        return max(0.0, ready - now)

    @asynccontextmanager
    async def _waiting_for_start(self, host: str) -> AsyncIterator[None]:
        """Changes to the host pause, or to a waiting page's place, wake sleepers and capacity
        waiters."""
        wake = asyncio.timeout(None)
        waiting = self._waiting.setdefault(host, set())
        waiting.add(wake)
        try:
            async with wake:
                yield
        except TimeoutError:
            if not wake.expired():
                raise
            # Back through admission: a new pause, policy or cancellation may apply.
        finally:
            waiting.remove(wake)
            if not waiting:
                del self._waiting[host]

    def _wake_waiters(self, host: str) -> None:
        for wake in self._waiting.get(host, ()):
            if not wake.expired():
                wake.reschedule(asyncio.get_running_loop().time())

    async def _start(
        self,
        url: str,
        host: str,
        condition: asyncio.Condition,
        *,
        connected: bool,
        deadline: float | None,
    ) -> Admission:
        address = normalize_url(url, keep_query=True)
        jitter = self._random() * self.settings.policy_defaults.default_jitter_s
        # An evidence call's plain requests start before others queued for the host, and its
        # pages of one host start in rank order (host_order.py).
        me = Waiter(urgent=urgent.get(), place=host_place.get(), optional=optional.get())
        queued = self._queued.setdefault(host, [])
        queued.append(me)
        # A page's place can change while it waits (its plain request was refused).
        unwatch = me.place.watch(partial(self._wake_waiters, host)) if me.place else None
        try:
            while True:
                admission = await (self.allows_connected(url) if connected else self.allows(url))
                if not admission.allowed:
                    return admission
                settings = self.settings
                checked = (
                    None
                    if connected or settings.policy_defaults.allow_private_hosts
                    else self._answers.get(host)
                )
                async with condition:
                    # Admission may go stale while another task holds the host lock.
                    if (
                        settings is not self.settings
                        or not self._policy_current()
                        or not self._same_answer(host, checked)
                    ):
                        continue
                    if pause := self._cooldown_past(host, address, deadline):
                        raise pause
                    limit, spacing = self._limits(host, jitter=jitter)
                    if (
                        host in self._pending_dispatch
                        or self._active.get(host, 0) >= limit
                        or goes_later(me, queued)
                    ):
                        if self.on_full_host and not me.optional and self._full(host):
                            self.on_full_host(host)
                        async with self._waiting_for_start(host):
                            await condition.wait()
                        continue
                    now = self._clock()
                    wait = (
                        max(
                            self._last_start.get(host, -float("inf")) + spacing,
                            self._throttle.pause(host, address, now=now)[0],
                        )
                        - now
                    )
                    if wait <= 0:
                        self._last_start[host] = self._clock()
                        self._active[host] = self._active.get(host, 0) + 1
                        if (token := _dispatch_token.get()) is not None:
                            self._pending_dispatch[host] = token
                        return admission
                async with self._waiting_for_start(host):
                    await self._sleep(wait)
        finally:
            queued.remove(me)
            if not queued:
                del self._queued[host]
            if unwatch is not None:
                unwatch()
            if me.urgent or me.place is not None:
                # Requests that let this one go first look again, also on cancellation.
                self._wake_waiters(host)

    def _full(self, host: str) -> bool:
        return self._active.get(host, 0) >= self._limits(host)[0]

    def wanted(self, host: str) -> bool:
        """Whether a request somebody needs waits because every place of this host is taken."""
        return any(not w.optional for w in self._queued.get(host, ())) and self._full(host)

    def _limits(self, host: str, *, jitter: float = 0.0) -> tuple[int, float]:
        defaults, rule = self.settings.policy_defaults, self._rule(host)
        bulk = current_job.get() in {"crawl", "batch"}
        if bulk:
            limit, spacing = self._throttle.limits(host, now=self._clock())
            # Built-in single-scrape defaults are not bulk caps. Explicit defaults and
            # effective home/machine host rules remain hard restrictions.
            if "default_max_concurrency" in defaults.model_fields_set:
                limit = min(limit, defaults.default_max_concurrency)
            if "default_min_interval_s" in defaults.model_fields_set:
                spacing = max(spacing, defaults.default_min_interval_s)
        else:
            limit, spacing = defaults.default_max_concurrency, defaults.default_min_interval_s
            if rule:
                limit = rule.max_concurrency if rule.max_concurrency is not None else limit
                spacing = rule.min_interval_s if rule.min_interval_s is not None else spacing
        if rule:
            limit = min(limit, rule.max_concurrency) if rule.max_concurrency is not None else limit
            spacing = max(spacing, rule.min_interval_s or 0)
        if bulk:
            spacing = max(spacing, self._crawl_delays.get(host, 0))
        elif discovery_file.get() and rule is None:
            # Sites publish these files for machines. Share two slots and keep every explicit floor.
            limit = min(limit, 2)
            if "default_min_interval_s" not in defaults.model_fields_set:
                spacing = 0.0
            if "default_jitter_s" not in defaults.model_fields_set:
                jitter = 0.0
        spacing = max(spacing, self._service_delays.get(host, 0))
        return limit, spacing if bulk else spacing + jitter

    def set_service_floor(self, url: str, delay: float) -> None:
        """Provider request limits apply to single scrapes as well as bulk jobs."""
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        self._service_delays[host] = max(delay, self._service_delays.get(host, 0))

    def set_crawl_delay(self, url: str, delay: float) -> None:
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        self._crawl_delays[host] = max(delay, self._crawl_delays.get(host, 0))

    def record_response(
        self,
        url: str,
        *,
        status: str,
        latency_s: float,
        http_status: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        # Transport headers already recorded a success. Body completion only adds a sample.
        if retry_after:
            self.record_cooldown(url, retry_after, http_status=http_status)
        if current_job.get() not in {"crawl", "batch"}:
            # Shared server cooldowns are global; adaptive throughput learns from bulk work.
            return
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        self._throttle.observe(
            host,
            status=status,
            latency_s=latency_s,
            http_status=http_status,
            now=self._clock(),
        )

    def record_cooldown(
        self, url: str, retry_after: str | None, *, http_status: int | None
    ) -> None:
        """Header feedback updates pauses before the body completes, in every request scope."""
        address = normalize_url(url, keep_query=True)
        host = urlsplit(address).hostname
        assert host is not None
        if self._throttle.cooldown(
            host, address, retry_after, http_status=http_status, now=self._clock()
        ):
            self._wake_waiters(host)

    @asynccontextmanager
    async def slot(
        self, url: str, *, connected: bool = False, deadline: float | None = None
    ) -> AsyncIterator[Admission]:
        dispatch = _dispatch_token.get()
        admission = await (self.allows_connected(url) if connected else self.allows(url))
        if not admission.allowed:
            yield admission
            return
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        condition = self._conditions.setdefault(host, asyncio.Condition())
        deadline = deadline if deadline is not None else host_wait_deadline.get()
        admission = await self._start(url, host, condition, connected=connected, deadline=deadline)
        try:
            yield admission
        finally:
            if admission.allowed:
                await self._release_slot(host, dispatch, condition)

    async def _release_slot(
        self, host: str, dispatch: _Dispatch | None, condition: asyncio.Condition
    ) -> None:
        # Cancellation can arrive while acquiring the lock, even during a prior cancellation.
        # Return the reservation before letting the last cancellation propagate.
        cancellation = None
        while True:
            try:
                async with condition:
                    if dispatch is not None:
                        if dispatch.clock is not None:
                            dispatch.clock.cancel()
                        if self._pending_dispatch.get(host) is dispatch:
                            del self._pending_dispatch[host]
                            self._last_start[host] = self._clock()
                    if dispatch is not None and dispatch.lent:
                        dispatch.lent = False
                        self._lent[host] -= 1
                    else:
                        self._active[host] -= 1
                    condition.notify_all()
                break
            except asyncio.CancelledError as exc:
                cancellation = exc
        if cancellation is not None:
            raise cancellation

    async def _acknowledge(self, host: str, dispatch: _Dispatch) -> None:
        async with self._conditions[host]:
            if dispatch.sent:
                return
            dispatch.sent = True
            if self._pending_dispatch.get(host) is dispatch:
                self._last_start[host] = self._clock()
                del self._pending_dispatch[host]
                self._conditions[host].notify_all()
            elif dispatch.silent:
                # Handed over after the host stopped waiting: space the next start from here.
                self._last_start[host] = self._clock()

    def _expect_reply(self, host: str, dispatch: _Dispatch) -> None:
        wait = self.settings.policy_defaults.silent_after_s
        if wait and dispatch.clock is None:  # A second call would lend two places.
            loop = asyncio.get_running_loop()
            # The timer keeps this request's context, so _limits sees its job.
            dispatch.clock = loop.call_later(wait, self._no_reply, host, dispatch)

    def _no_reply(self, host: str, dispatch: _Dispatch) -> None:
        """A silent request stops holding the host's other starts (docs/DESIGN.md section 7).

        Its handoff is no longer waited for, and its place is lent out: at most as many
        places as the host allows at once, and none where a configured cap covers the host.
        """
        dispatch.silent = True
        if self._pending_dispatch.get(host) is dispatch:
            del self._pending_dispatch[host]
        limit, _ = self._limits(host)
        if not self._capped(host) and self._lent.get(host, 0) < limit:
            dispatch.lent = True
            self._active[host] -= 1
            self._lent[host] = self._lent.get(host, 0) + 1
        self._wake_waiters(host)

    def _capped(self, host: str) -> bool:
        """A configured cap counts every open request, answered or not."""
        if "default_max_concurrency" in self.settings.policy_defaults.model_fields_set:
            return True
        rules = (*self.settings.policy, *self.settings.machine_policy.rules)
        return any(
            rule.max_concurrency is not None and _matches(host, rule.host.lower().rstrip("."))
            for rule in rules
        )

    def _reply_arrived(self, host: str, dispatch: _Dispatch) -> None:
        """Headers arrived: the request holds a place again, even above the limit."""
        if dispatch.clock is not None:
            dispatch.clock.cancel()
        if dispatch.lent:
            dispatch.lent = False
            self._lent[host] -= 1
            self._active[host] += 1

    @asynccontextmanager
    async def network_slot(self, url: str) -> AsyncIterator[DispatchLease]:
        """Reserve one start until the transport confirms handoff; share normal capacity."""
        dispatch = _Dispatch()
        async with AsyncExitStack() as stack:
            token = _dispatch_token.set(dispatch)
            try:
                admission = await stack.enter_async_context(self.slot(url))
            finally:
                _dispatch_token.reset(token)

            def host() -> str:
                name = urlsplit(normalize_url(url)).hostname
                assert name is not None
                return name

            async def acknowledge() -> None:
                if admission.allowed:
                    await self._acknowledge(host(), dispatch)

            def expect_reply() -> None:
                if admission.allowed:
                    self._expect_reply(host(), dispatch)

            def answered() -> None:
                if admission.allowed:
                    self._reply_arrived(host(), dispatch)

            yield DispatchLease(admission, acknowledge, expect_reply, answered)
