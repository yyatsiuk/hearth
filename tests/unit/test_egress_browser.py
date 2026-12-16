"""Only the configured relay peer is accepted, and proxied Chrome prevents UDP escape."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hearth.config import BrowserSettings, Settings
from hearth.egress.browser import BrowserRouting
from hearth.egress.errors import EgressUnavailable
from hearth.engine.browser.driver import ChromeManager, hidden_launch_args
from hearth.engine.browser.fetch import BrowserFetch
from hearth.policy.gate import PolicyGate
from hearth.reading.request_budget import RequestBudget, network_slot
from hearth.request_context import copy_host_scope, host_place, standing_in
from tests.unit.test_host_order import Place


@pytest.mark.parametrize(
    "address,port", [("127.0.0.1", 4567), ("127.0.0.2", 4567), ("127.0.0.1", 1)]
)
def test_proxy_peer_must_match_exact_relay_endpoint(address: str, port: int) -> None:
    bridge = SimpleNamespace(
        proxy={"server": "http://127.0.0.1:4567"},
        check=lambda: None,
        forwarded_ip_version=lambda url: 6,
    )
    gate = PolicyGate(Settings())
    reader = BrowserFetch(SimpleNamespace(), gate, "https://example-forum.com/", proxy=bridge)
    version = reader._check_address(
        {"remoteIPAddress": address, "remotePort": port, "url": "https://example-forum.com/"}
    )
    if address == "127.0.0.1" and port == 4567:
        assert version == 6 and reader.failure is None
    else:
        assert version is None and isinstance(reader.failure, EgressUnavailable)
    direct = BrowserFetch(SimpleNamespace(), gate, "https://example-forum.com/")
    assert direct._check_address({"remoteIPAddress": address, "remotePort": port}) is None
    assert isinstance(direct.failure, PermissionError)


async def test_only_proxy_browser_disables_non_proxied_udp_and_keeps_automation_visible(
    tmp_path: Path,
) -> None:
    for proxied in (False, True):
        launch = AsyncMock()
        manager = ChromeManager(BrowserSettings(mode="headless"), proxied=proxied)
        # Windows compares an installed Chrome with Playwright's own before the launch.
        chromium = SimpleNamespace(launch=launch, executable_path="missing")
        manager._playwright = SimpleNamespace(chromium=chromium)
        await manager._launch()
        args = launch.call_args.kwargs["args"]
        expected = "--webrtc-ip-handling-policy=disable_non_proxied_udp"
        assert (expected in args) is proxied
        assert "--enable-automation" in args
        assert not any("user-agent" in arg or "stealth" in arg for arg in args)
        hidden = hidden_launch_args(tmp_path, BrowserSettings(), proxied=proxied)
        assert (expected in hidden) is proxied


def test_hidden_chrome_disables_its_background_networking(tmp_path: Path) -> None:
    args = hidden_launch_args(tmp_path, BrowserSettings())
    assert "--disable-background-networking" in args
    disabled = next(
        (arg.split("=", 1)[1] for arg in args if arg.startswith("--disable-features=")), ""
    )
    assert {"AimEnabled", "PreconnectToSearch"} <= set(disabled.split(","))
    # Chrome's HTTPS-First balanced mode stops an http fallback to ask a person
    # (net::ERR_BLOCKED_BY_CLIENT); in this window no one can answer. One switch only: a
    # second --disable-features would replace the first.
    assert "HttpsFirstBalancedModeAutoEnable" in disabled.split(",")
    assert sum(arg.startswith("--disable-features=") for arg in args) == 1


@pytest.mark.parametrize("forwarded", [False, True])
def test_intercepted_download_requires_the_bridges_verified_delivery(forwarded: bool) -> None:
    url = "https://example-forum.com/download"
    bridge = SimpleNamespace(
        check=lambda: None,
        was_forwarded=lambda candidate: forwarded and candidate == url,
    )
    routing = BrowserRouting(PolicyGate(Settings()), bridge)
    if forwarded:
        routing.check_download_peer(url)
    else:
        with pytest.raises(EgressUnavailable):
            routing.check_download_peer(url)


async def test_copy_browser_callbacks_keep_the_refused_host_out_of_scope() -> None:
    async def resolve(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    gate = PolicyGate(Settings(), resolver=resolve)
    with copy_host_scope(frozenset({"example-forum.com"})):
        routing = BrowserRouting(gate, None)
    url = "https://www.example-forum.com/redirected"
    assert (await gate.allows(url)).allowed
    assert not (await routing.admit(url)).allowed
    assert (await routing.admit("https://other.example.org/page")).allowed


def test_browser_callbacks_carry_the_page_place_of_the_read_that_made_them() -> None:
    # Chrome's events run in the context of whichever read launched Chrome; the render's
    # main-frame admission must queue under its own page's place (host_order.py).
    page, stale = Place(object(), 0), Place(object(), 2)
    token = host_place.set(page)
    try:
        routing = BrowserRouting(PolicyGate(Settings()), None)
        host_place.set(stale)
        with routing.request_scope():
            rendering = host_place.get()
            assert rendering is not None and rendering.call is page.call
            # A render that a plain read may still replace goes after the call's other requests.
            assert rendering.key(urgent=False) == (1, 0)
        assert host_place.get() is stale
    finally:
        host_place.reset(token)


class _Slot:
    """An evidence page as a request budget sees it: only its call's deadline."""

    def __init__(self, deadline: float) -> None:
        self.deadline = deadline


async def test_browser_callbacks_wait_by_their_own_calls_deadline() -> None:
    # The Chrome-launching read's page, from a call long over, must not refuse a short host
    # pause that the rendering page's own call has time for.
    async def resolve(host: str) -> tuple[str, ...]:
        return ("93.184.216.34",)

    gate = PolicyGate(Settings(), resolver=resolve)
    url = "https://pages.example.org/page"
    gate.record_cooldown(url, "0.3", http_status=503)
    now = asyncio.get_running_loop().time()
    token = standing_in.set(_Slot(now + 5))  # type: ignore[arg-type]
    try:
        routing = BrowserRouting(gate, None)
    finally:
        standing_in.reset(token)
    standing_in.set(_Slot(now - 1))  # type: ignore[arg-type]
    with routing.request_scope():
        async with (
            RequestBudget(5, exclude_queue=False) as budget,
            network_slot(gate, url, budget=budget) as lease,
        ):
            assert lease.admission.allowed
