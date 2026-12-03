"""Listed ad and tracker hosts are refused before admission; the main document never is."""

import re
from importlib.resources import files
from types import SimpleNamespace
from typing import Any

import pytest

from hearth.config import PolicySettings, Settings
from hearth.engine.browser.ad_hosts import NEVER_LISTED, AdBlock, listed, listed_hosts, parse_hosts
from hearth.engine.browser.fetch import BrowserFetch
from hearth.engine.browser_recovery.guard import NetworkGuard
from hearth.policy.gate import PolicyGate
from hearth.ports import Admission

HOSTS = frozenset({"doubleclick.net", "adnxs.com"})


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("doubleclick.net", True),
        ("securepubads.g.doubleclick.net", True),
        ("IB.ADNXS.COM.", True),
        ("notdoubleclick.net", False),
        ("doubleclick.net.example.com", False),
        ("adnxs.co", False),
        ("example.com", False),
        ("", False),
    ],
)
def test_a_host_and_its_subdomains_match_a_look_alike_does_not(host: str, expected: bool) -> None:
    assert listed(host, HOSTS) is expected


def test_the_main_document_is_never_refused_and_refusals_are_counted() -> None:
    block = AdBlock(HOSTS)
    assert not block.refuses("https://ad.doubleclick.net/clk?x=1", main_document=True)
    assert not block.refuses("https://example.com/app.js", main_document=False)
    assert block.meta() == {}
    assert block.refuses("https://ib.adnxs.com/ut/v3", main_document=False)
    assert block.refuses("wss://adnxs.com/socket", main_document=False)
    assert block.meta() == {"blocked_requests": "2"}


def test_an_empty_list_refuses_nothing() -> None:
    block = AdBlock(frozenset())
    assert not block.refuses("https://securepubads.g.doubleclick.net/gpt.js", main_document=False)
    assert block.meta() == {}


class _CountingGate(PolicyGate):
    def __init__(self) -> None:
        super().__init__(Settings(policy_defaults=PolicySettings(allow_private_hosts=True)))
        self.asked: list[str] = []

    async def allows(self, url: str) -> Admission:
        self.asked.append(url)
        return await super().allows(url)


async def _paused(fetch: BrowserFetch, requests: list[tuple[str, str, str]]) -> list[Any]:
    commands: list[tuple[str, dict[str, Any]]] = []

    async def send(method: str, params: dict[str, Any]) -> dict[str, Any]:
        commands.append((method, params))
        return {}

    for identifier, url, resource in requests:
        await fetch._handle(
            {
                "requestId": identifier,
                "request": {"url": url},
                "resourceType": resource,
                "frameId": "child" if resource == "Script" else "main",
            },
            SimpleNamespace(send=send),
        )
    return commands


async def test_a_listed_subresource_is_refused_before_the_gate_is_asked() -> None:
    gate = _CountingGate()
    fetch = BrowserFetch(SimpleNamespace(), gate, "http://127.0.0.1/article", ad_hosts=HOSTS)
    fetch._main_frame = "main"
    commands = await _paused(
        fetch,
        [
            ("ad", "http://securepubads.g.doubleclick.net/tag/js/gpt.js", "Script"),
            ("frame", "http://ib.adnxs.com/frame", "Document"),
            ("page", "http://127.0.0.1/app.js", "Script"),
        ],
    )
    failed = {"errorReason": "BlockedByClient"}
    assert ("Fetch.failRequest", {"requestId": "ad", **failed}) in commands
    assert ("Fetch.continueRequest", {"requestId": "page"}) in commands
    assert all("doubleclick" not in url for url in gate.asked)
    # A Document in the main frame is the page itself: a page on a listed host still reads.
    assert ("Fetch.failRequest", {"requestId": "frame", **failed}) not in commands
    assert fetch.ad_block.meta() == {"blocked_requests": "1"}


async def test_with_the_switch_off_listed_hosts_are_asked_like_any_other() -> None:
    gate = _CountingGate()
    fetch = BrowserFetch(SimpleNamespace(), gate, "http://127.0.0.1/article")
    fetch._main_frame = "main"
    await _paused(fetch, [("ad", "http://127.0.0.1/gpt.js", "Script")])
    assert gate.asked == ["http://127.0.0.1/gpt.js"]
    assert fetch.ad_block.meta() == {}


async def test_the_context_route_refuses_listed_hosts_but_not_the_page() -> None:
    page = SimpleNamespace()
    page.main_frame = SimpleNamespace(page=page, name="main")
    child = SimpleNamespace(page=page, name="child")
    fetch = BrowserFetch(page, _CountingGate(), "http://ad.doubleclick.net/", ad_hosts=HOSTS)  # type: ignore[arg-type]
    outcomes: list[str] = []

    def route(url: str, *, navigation: bool, frame: object) -> Any:
        async def abort(reason: str) -> None:
            outcomes.append(f"abort {url}")

        async def continue_() -> None:
            outcomes.append(f"continue {url}")

        request = SimpleNamespace(url=url, is_navigation_request=lambda: navigation, frame=frame)
        return SimpleNamespace(request=request, abort=abort, continue_=continue_)

    await fetch._admit(route("http://adnxs.com/ad.js", navigation=False, frame=child))
    await fetch._admit(route("http://adnxs.com/frame", navigation=True, frame=child))
    await fetch._admit(route("http://ad.doubleclick.net/", navigation=True, frame=page.main_frame))
    await fetch._admit(route("http://127.0.0.1/own.js", navigation=False, frame=child))
    assert outcomes == [
        "abort http://adnxs.com/ad.js",
        "abort http://adnxs.com/frame",
        "continue http://ad.doubleclick.net/",
        "continue http://127.0.0.1/own.js",
    ]
    assert fetch.ad_block.refused == 2


async def test_the_recovery_browser_refuses_listed_hosts_too() -> None:
    commands: list[tuple[str, dict[str, Any]]] = []

    async def send(method: str, params: dict[str, Any], session: str) -> dict[str, Any]:
        commands.append((method, params))
        return {}

    browser = SimpleNamespace(cdp=SimpleNamespace(send=send), session_id="s")
    gate = _CountingGate()
    guard = NetworkGuard(browser, gate, {"server": "http://127.0.0.1:1"}, HOSTS)  # type: ignore[arg-type]
    guard.main_frame = "main"
    await guard.handle(
        {
            "method": "Fetch.requestPaused",
            "params": {
                "requestId": "ad",
                "request": {"url": "https://ib.adnxs.com/ut/v3"},
                "resourceType": "XHR",
                "frameId": "main",
            },
        }
    )
    assert commands == [
        ("Fetch.failRequest", {"requestId": "ad", "errorReason": "BlockedByClient"})
    ]
    assert gate.asked == []
    assert guard.ad_block.meta() == {"blocked_requests": "1"}


def test_the_switch_is_on_by_default_in_its_own_section_outside_the_fingerprint() -> None:
    settings = Settings()
    assert settings.ad_blocking.enabled is True
    assert "ad_blocking" not in settings.policy_inputs()
    off = Settings(ad_blocking={"enabled": False})
    assert off.policy_hash == settings.policy_hash


_HOST = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")


def _related(a: str, b: str) -> bool:
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def test_ad_hosts_list_hygiene() -> None:
    text = files("hearth.engine.browser").joinpath("ad_hosts.txt").read_text("utf-8")
    entries = [
        line.split("#", 1)[0].strip() for line in text.splitlines() if line.split("#", 1)[0].strip()
    ]
    assert entries, "the list is empty"
    assert len(entries) == len(set(entries)), "a host is listed twice"
    assert parse_hosts(text) == listed_hosts() == frozenset(entries)
    for entry in entries:
        assert _HOST.fullmatch(entry), f"not a plain lower-case host name: {entry!r}"
        # A subdomain of a listed host is already covered by it.
        covering = [other for other in entries if entry.endswith("." + other)]
        assert not covering, f"{entry} is already covered by {covering}"
        for group, never in NEVER_LISTED.items():
            clash = [name for name in never if _related(entry, name)]
            assert not clash, f"{entry} overlaps {clash} ({group})"
    # Every block of entries is introduced by a comment naming its group.
    previous = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            assert previous, f"{stripped} has no group comment above it"
        previous = stripped if stripped else ""


def test_the_never_list_names_are_plain_hosts() -> None:
    for group, names in NEVER_LISTED.items():
        assert names, group
        for name in names:
            assert _HOST.fullmatch(name), f"{group}: {name!r}"


def test_a_page_on_a_listed_site_loads_that_sites_own_hosts() -> None:
    block = AdBlock(HOSTS, "https://www.adnxs.com/about")
    assert not block.refuses("https://acdn.adnxs.com/site.css", main_document=False)
    assert block.refuses("https://securepubads.g.doubleclick.net/gpt.js", main_document=False)
    assert block.refused == 1


def test_the_page_site_follows_the_main_document_through_redirects() -> None:
    block = AdBlock(HOSTS, "https://ad.doubleclick.net/clk?u=1")
    # The click tracker redirects to an article: doubleclick is a third party there.
    assert not block.refuses("https://publisher.example/article", main_document=True)
    assert block.refuses("https://ad.doubleclick.net/pixel", main_document=False)
    assert block.meta() == {"blocked_requests": "1"}
