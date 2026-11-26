"""Bind Chrome callbacks to a job and verify its configured relay peer."""

from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

from hearth.egress.bridge import ProxyBridge
from hearth.egress.context import current_trace
from hearth.egress.errors import EgressUnavailable
from hearth.ports import Admission, Gatekeeper
from hearth.request_context import (
    copy_excluded_hosts,
    copy_host_scope,
    current_job,
    host_place,
    request_scope,
    standing_in,
)


class BrowserRouting:
    def __init__(self, gate: Gatekeeper, proxy: ProxyBridge | None) -> None:
        self.gate, self.proxy = gate, proxy
        self.job, self.trace = current_job.get(), current_trace.get()
        self._excluded_hosts = copy_excluded_hosts.get()
        # An evidence call's page: its render's main-frame request queues as a render of it
        # (host_order.py).
        self._place = place.rendering() if (place := host_place.get()) is not None else None
        # Its call's deadline bounds how long the render may wait out a host pause.
        self._slot = standing_in.get()

    @contextmanager
    def request_scope(self) -> Iterator[None]:
        # Playwright callbacks may run outside the caller's task context: they inherit the
        # context of the read that launched Chrome.
        place, slot = host_place.set(self._place), standing_in.set(self._slot)
        try:
            with request_scope(self.job), copy_host_scope(self._excluded_hosts):
                yield
        finally:
            standing_in.reset(slot)
            host_place.reset(place)

    @property
    def route(self) -> str:
        return self.trace.primary if self.trace else "configured"

    def check(self) -> None:
        if self.proxy:
            self.proxy.check()

    async def admit(self, url: str) -> Admission:
        with self.request_scope():
            admission = await self.gate.allows(url)
            if admission.allowed:
                if self.trace:
                    self.trace.record(admission.egress)
                if self.proxy:
                    await self.proxy.validate(url)
                elif admission.egress != "direct":
                    raise EgressUnavailable(admission.egress)
            return admission

    def check_peer(self, address: str, port: object) -> None:
        if self.proxy:
            self.proxy.check()
            endpoint = urlsplit(self.proxy.proxy["server"])
            if address != endpoint.hostname or port != endpoint.port:
                raise EgressUnavailable(self.route)
        elif not self.gate.address_allowed(address):
            raise PermissionError(f"private_address: connected address {address} is denied")

    def check_download_peer(self, url: str) -> None:
        assert self.proxy is not None
        self.proxy.check()
        # Intercepted proxy downloads report Unknown space; require the bridge's verified send.
        if not self.proxy.was_forwarded(url):
            raise EgressUnavailable(self.route)
