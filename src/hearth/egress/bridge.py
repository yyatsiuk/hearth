"""Authenticated loopback bridge for one immutable egress policy identity."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from hearth.cleanup import finish_cleanup
from hearth.egress.addresses import open_admitted
from hearth.egress.bridge_http import (
    MAX_HEADERS,
    ProxyRequest,
    authenticated_head,
    parse_request,
    read_head,
    respond,
)
from hearth.egress.dispatch import DISPATCH_HEADER, BeforeOrigin, OriginDispatch
from hearth.egress.errors import EgressUnavailable, OriginRefused, origin_refusal
from hearth.egress.selection import (
    ResolvedRoute,
    resolve_route,
    resolve_target,
)
from hearth.egress.tunnel import DownstreamClosed, idle_timeout, open_tunnel, relay
from hearth.policy.gate import PolicyGate
from hearth.ports import Gatekeeper
from hearth.request_context import Job, current_job, request_scope
from hearth.text.urls import normalize_url

log = logging.getLogger(__name__)


# Browser download checks consult recent sends. Forgetting a receipt fails that check closed.
_MAX_FORWARDED = 4096


@dataclass(frozen=True)
class _Forwarding:
    task: asyncio.Task[None]
    url: str
    route: str
    address: str


class ProxyBridge:
    def __init__(
        self,
        gate: Gatekeeper,
        job: Job | None = None,
        *,
        direct_only: bool = False,
        on_failure: Callable[[ProxyBridge], Awaitable[None]] | None = None,
    ) -> None:
        self._direct_only = direct_only
        self._on_failure = on_failure
        self.gate, self.job = gate, job or current_job.get()
        self.failure: EgressUnavailable | None = None
        self._username, self._password = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        self._settings = gate.settings if isinstance(gate, PolicyGate) else None
        self._forwarding: dict[int, _Forwarding] = {}
        self._identity = "direct"
        self._route = "direct"
        self._server: asyncio.Server | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._closed = False
        self._dispatches: dict[str, OriginDispatch] = {}
        self._forwarded: OrderedDict[tuple[str, str], Literal[4, 6] | None] = OrderedDict()
        self._refusals: dict[str, OriginRefused | EgressUnavailable | PermissionError] = {}

    def refusal(self, url: str) -> OriginRefused | EgressUnavailable | PermissionError | None:
        self.check()
        return self._refusals.get(self._origin(url))

    @contextmanager
    def dispatch(self, url: str, callback: BeforeOrigin) -> Iterator[tuple[str, OriginDispatch]]:
        token = secrets.token_urlsafe(32)
        hook = OriginDispatch(normalize_url(url), callback)
        self._dispatches[token] = hook
        try:
            yield token, hook
        finally:
            hook.close()
            self._dispatches.pop(token, None)

    def _record_forward(self, request: ProxyRequest, address: str) -> None:
        key = self._receipt_key(request.url)
        version: Literal[4, 6] = 6 if ":" in address else 4
        # Several tunnels to an origin may coexist. Report the family only if unambiguous.
        self._forwarded[key] = version if self._forwarded.get(key, version) == version else None
        self._forwarded.move_to_end(key)
        if len(self._forwarded) > _MAX_FORWARDED:
            self._forwarded.popitem(last=False)

    def _receipt_key(self, url: str) -> tuple[str, str]:
        normalized = normalize_url(url)
        if normalized.startswith("https://"):
            return ("connect", self._origin(normalized))
        return ("http", normalized)

    def was_forwarded(self, url: str) -> bool:
        return self._receipt_key(url) in self._forwarded

    def forwarded_ip_version(self, url: str) -> Literal[4, 6] | None:
        """Chrome sees a loopback proxy; the relay saw the origin's admitted IP."""
        return self._forwarded.get(self._receipt_key(url))

    @staticmethod
    def _origin(url: str) -> str:
        parsed = urlsplit(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return f"{parsed.scheme}://{parsed.hostname}:{port}"

    async def _authorize_origin(self, request: ProxyRequest) -> bool:
        tokens = [value for key, value in request.headers if key.lower() == DISPATCH_HEADER.lower()]
        if not tokens:
            return True
        hook = self._dispatches.get(tokens[0]) if len(tokens) == 1 else None
        if hook is None or hook.url != normalize_url(request.url):
            return False
        return await hook.authorize()

    @property
    def proxy(self) -> dict[str, str]:
        if self._server is None or self._closed:
            raise RuntimeError("Proxy bridge is not running")
        port = self._server.sockets[0].getsockname()[1]
        return {
            "server": f"http://127.0.0.1:{port}",
            "username": self._username,
            "password": self._password,
            "bypass": "<-loopback>",
        }

    async def start(self) -> ProxyBridge:
        if self._closed:
            raise RuntimeError("Closed proxy bridge cannot restart")
        if self._server is not None:
            return self
        if isinstance(self.gate, PolicyGate):
            if not await self.gate.refresh_policy():
                raise EgressUnavailable(self._route)
            self._settings = self.gate.settings
            self._identity = self._settings.policy_hash
            self._route = getattr(self.gate.settings.routing, self.job)
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0, limit=MAX_HEADERS)
        self._watcher = asyncio.create_task(self._watch_policy())
        return self

    def check_open(self) -> None:
        if self.failure:
            raise self.failure
        if self._closed:
            raise EgressUnavailable(self._route)

    def policy_changed(self) -> bool:
        if not isinstance(self.gate, PolicyGate):
            return False
        try:
            return (
                bool(self.gate.policy_error)
                or self.gate.settings.policy_hash != self._identity
                or self.gate.settings.policy_files_changed()
            )
        except (OSError, ValueError):
            return True

    def check(self, route: ResolvedRoute | None = None) -> None:
        if route is not None and self._identity != route.identity:
            raise EgressUnavailable(route.name)
        self.check_open()
        if self.policy_changed():
            error = EgressUnavailable(self._route)
            if self._on_failure is None:
                self._fail(error)
            raise error

    def pinned_address(self, client_port: int) -> str | None:
        """The origin IP behind this exact loopback connection, if it is still forwarding."""
        connection = self._forwarding.get(client_port)
        return connection.address if connection else None

    async def check_stream(self, url: str, route: str, address: str | None = None) -> None:
        """Established HTTP reads can drain across edits that still admit their peer and route."""
        self.check_open()
        if not self.policy_changed():
            return
        if self._on_failure is None:
            self.check()
            return
        assert isinstance(self.gate, PolicyGate) and self._settings is not None
        host = urlsplit(normalize_url(url)).hostname
        assert host is not None
        with request_scope(self.job):
            admission = await self.gate.admit_host(host)
        if (
            not admission.allowed
            or admission.egress != route
            or self.gate.settings.egress.get(route) != self._settings.egress.get(route)
            or (address is not None and not self.gate.address_allowed(address))
            # The relay can finish before headers reach HTTPX. Without its pinned
            # address, a previously private-enabled read cannot prove it is public.
            or (
                address is None
                and self._settings.policy_defaults.allow_private_hosts
                and not self.gate.settings.policy_defaults.allow_private_hosts
            )
        ):
            raise EgressUnavailable(route)

    async def validate(self, url: str) -> tuple[str, ...]:
        if isinstance(self.gate, PolicyGate):
            await self.gate.refresh_policy()
        self.check()
        return await resolve_target(self.gate, url)

    def _fail(
        self, failure: EgressUnavailable, *, response_writer: asyncio.StreamWriter | None = None
    ) -> None:
        self.failure = self.failure or failure
        for writer in tuple(self._writers):
            if writer is not response_writer:
                writer.close()
        current = asyncio.current_task()
        for task in tuple(self._tasks):
            if task is not current:
                task.cancel()

    async def _watch_policy(self) -> None:
        while True:
            await asyncio.sleep(0.25)
            if isinstance(self.gate, PolicyGate):
                await self.gate.refresh_policy()
            try:
                self.check()
            except EgressUnavailable:
                if self._on_failure is None:
                    return
                await self._on_failure(self)
                if self._closed or self.failure:
                    return
                # Retired HTTP pools can still own tunnels. A later denial of their
                # actual origin, pinned address or route must also stop a stalled read.
                for stream in tuple(self._forwarding.values()):
                    try:
                        await self.check_stream(stream.url, stream.route, stream.address)
                    except EgressUnavailable:
                        stream.task.cancel()

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._serve(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _serve(  # noqa: PLR0915 - stages share an authenticated socket lifetime
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writers.add(writer)
        upstream: asyncio.StreamWriter | None = None
        authenticated = False
        route_name = self._route
        started = time.monotonic()
        phase = "request_headers"
        host = ""
        origin = ""
        try:
            async with asyncio.timeout(15):
                head = await read_head(reader)
                authenticated = authenticated_head(head, self._username, self._password)
                if not authenticated:
                    await respond(writer, 407)
                    return
                request = parse_request(head)
                origin = self._origin(request.url)
                phase = "target_admission"
                host = urlsplit(request.url).hostname or ""
                addresses = await self.validate(request.url)
                phase = "route_selection"
                route = await resolve_route(self.gate, request.url, self.job)
                route_name = route.name
                self.check()
                if self._direct_only and route.name != "direct":
                    raise PermissionError("Original-public reads require a direct route")
                if route.identity != self._identity:
                    raise EgressUnavailable(route.name)
                target = urlsplit(request.url)
                phase = "open_tunnel"
                port = target.port or (443 if target.scheme == "https" else 80)
                address, remote, upstream = await open_admitted(
                    route, addresses, port, self.gate, open_tunnel
                )
                self._writers.add(upstream)
                self.check()
                phase = "request_body"
                body = await reader.readexactly(request.body_length)
            phase = "forward"
            if not await self._authorize_origin(request):
                await respond(writer, 502)
                return
            self.check()
            with self._track_peer(writer, request.url, route.name, address):
                self._record_forward(request, address)
                await self._forward(request, body, reader, writer, remote, upstream)
        except asyncio.CancelledError:
            raise
        except DownstreamClosed:
            log.debug("Proxy client closed a response early; route=%s", route_name)
        except (
            OSError,
            ValueError,
            TimeoutError,
            EgressUnavailable,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as error:
            refusal = (
                origin_refusal(error)
                if route_name == "direct" and phase in {"open_tunnel", "forward"}
                else None
            )
            if refusal:
                self._refusals[origin] = refusal
            elif authenticated:
                if self._on_failure is not None and self.policy_changed():
                    # Refuse this old connection without turning a setup error into a
                    # response from the origin or resetting other admitted readers.
                    return
                failure = (
                    error if isinstance(error, EgressUnavailable) else EgressUnavailable(route_name)
                )
                failure.diagnostics.update(
                    bridge_phase=phase,
                    bridge_ms=int((time.monotonic() - started) * 1000),
                    cause=type(error.__cause__ or error).__name__,
                    hop_host=host,
                )
                self._record_failure(origin, phase, error, failure, writer)
            if phase != "forward":
                with suppress(OSError):
                    await respond(writer, 502 if authenticated else 407)
        finally:
            for stream in (upstream, writer):
                if stream:
                    self._writers.discard(stream)
                    stream.close()
                    with suppress(OSError):
                        await stream.wait_closed()

    def _record_failure(
        self,
        origin: str,
        phase: str,
        error: BaseException,
        failure: EgressUnavailable,
        writer: asyncio.StreamWriter,
    ) -> None:
        # On the direct browser route, a failed asset must not cancel a healthy article.
        # A required proxy or policy generation failure still invalidates its relay.
        if self._direct_only and phase == "request_headers" and isinstance(error, ValueError):
            # Chrome can request an unsupported protocol upgrade before we have an origin.
            return
        if self._direct_only and origin:
            if isinstance(error, PermissionError):
                self._refusals[origin] = error
                return
            if phase in {"open_tunnel", "forward"}:
                self._refusals[origin] = failure
                return
        self._fail(failure, response_writer=writer)

    @contextmanager
    def _track_peer(
        self, writer: asyncio.StreamWriter, url: str, route: str, address: str
    ) -> Iterator[None]:
        if self._on_failure is None:
            yield
            return
        task = asyncio.current_task()
        assert task is not None
        port = writer.get_extra_info("peername")[1]
        self._forwarding[port] = _Forwarding(task, url, route, address)
        try:
            yield
        finally:
            self._forwarding.pop(port, None)

    async def _forward(
        self,
        request: ProxyRequest,
        body: bytes,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        remote: asyncio.StreamReader,
        upstream: asyncio.StreamWriter,
    ) -> None:
        if request.method != "CONNECT":
            upstream.write(request.origin_head() + body)
            await upstream.drain()
            async with idle_timeout() as idle:
                await relay(remote, writer, downstream="writer", idle=idle)
            return
        await respond(writer, 200)
        # A long download leaves the browser's direction silent, so both share one limit.
        async with idle_timeout() as idle:
            tasks = (
                asyncio.create_task(relay(reader, upstream, downstream="reader", idle=idle)),
                asyncio.create_task(relay(remote, writer, downstream="writer", idle=idle)),
            )
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self) -> None:
        self._closed = True
        if self._server:
            self._server.close()
        if self._watcher and self._watcher is not asyncio.current_task():
            self._watcher.cancel()
            await asyncio.gather(self._watcher, return_exceptions=True)
        # Connections end before the server is awaited: since Python 3.12 wait_closed()
        # waits for every open connection, and a site can keep an idle keep-alive tunnel
        # open for a minute. That held a finished recovery read for 28-36 s (2026-11-26).
        for writer in tuple(self._writers):
            writer.close()
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._server:
            await self._server.wait_closed()

    async def __aenter__(self) -> ProxyBridge:
        return await self.start()

    async def __aexit__(self, *exc: object) -> None:
        await finish_cleanup(self.close())
