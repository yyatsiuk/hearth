"""Where the person's own browser sits in the ladder after a visitor check.

Order after a blocked public read: browser recovery (when enabled), then the connected
browser for a listed site, then an open or archived copy, then paid recovery. The
connected step here is the production `AfterCheck` over a `ConnectedBrowser` whose read is
a spy, so nothing reaches Chrome or the network.
"""

from contextlib import nullcontext
from datetime import UTC, datetime

import httpx
import pytest

from hearth.config import RecoverySettings, Settings
from hearth.connected_browser.after_check import MET_CHECK, READ, UNAVAILABLE, AfterCheck
from hearth.connected_browser.protocol import Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine import Engine
from hearth.engine.browser_recovery.reader import RecoveryRead
from hearth.engine.direct import DirectClient
from hearth.engine.signed_in import signed_in_scope
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output import render_document
from hearth.policy import PolicyGate
from hearth.request_context import glance, live_only, request_scope
from tests.support.engine_defaults import SchemeGate
from tests.unit.engine.test_recovery_router import (
    BODY,
    PAGE,
    RECENT,
    FakeBrowser,
    PublicGate,
    RestrictedGate,
    Services,
    StoreCache,
    _availability,
    _doc,
    _snapshot,
)

ORIGIN = "https://docs.example.org"
CHECK = BlockInfo(
    kind="waf_generic",
    evidence="Press the button to proceed.",
    suggestion="This site requires a human-operated browser.",
)
SIGNED_IN_TEXT = "The signed-in page, read in the person's own Chrome."


def blocked() -> Document:
    return _doc(PAGE, "blocked", CHECK)


class Spy:
    """The connected browser's read: records each call and answers as told."""

    def __init__(self, answer: Document | None = None) -> None:
        self.answer = answer or Document(
            url=PAGE,
            final_url=PAGE,
            status="ok",
            markdown=SIGNED_IN_TEXT,
            tier="connected_browser",
            fetched_at=datetime.now(UTC),
        )
        self.calls: list[str] = []
        self.order: list[str] | None = None

    async def __call__(
        self, url: str, options: ScrapeOptions, *, automatic: bool, after: str
    ) -> Document:
        assert automatic and after == "check"
        self.calls.append(url)
        if self.order is not None:
            self.order.append("connected")
        return self.answer


def connected_browser(
    monkeypatch: pytest.MonkeyPatch, spy: Spy, *, connect: bool = True
) -> ConnectedBrowser:
    # The read after a visitor check needs a limits entry for the origin; one without
    # `path_prefixes` allows every path under the hourly ceiling.
    config = Settings(
        connected_check_fallback={"origins": [ORIGIN]},
        connected_read_limits=[{"origin": ORIGIN}],
    )
    browser = ConnectedBrowser(PolicyGate(config))
    if connect:
        browser.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    monkeypatch.setattr(browser, "scrape", spy)
    return browser


async def scrape(
    monkeypatch: pytest.MonkeyPatch,
    browser: FakeBrowser,
    connected: ConnectedBrowser | None,
    *,
    services: Services | None = None,
    cache: StoreCache | None = None,
    gate: SchemeGate | None = None,
    unlock_available: bool = False,
    order: list[str] | None = None,
    recovered: Document | None = None,
) -> Document:
    settings = Settings(
        recovery=RecoverySettings(archive=True, open_copy=False),
        browser_recovery={"enabled": order is not None},
    )
    async with Engine(
        settings, cache=cache or StoreCache(), gate=gate or PublicGate(), passes=None
    ) as engine:
        engine.unlock_available = unlock_available
        await engine.direct.close()
        engine.direct = DirectClient(
            engine.gate, transport=httpx.MockTransport(services or Services())
        )
        monkeypatch.setattr(engine, "_browser_scrape", browser)
        if order is not None:

            async def recovery(
                document: Document, options: ScrapeOptions, deadline: float
            ) -> RecoveryRead | None:
                order.append("browser_recovery")
                return RecoveryRead(recovered) if recovered is not None else None

            async def paid(document: Document, *args: object, **kwargs: object) -> Document:
                order.append(f"paid:{document.status}")
                return document

            monkeypatch.setattr(engine._recovery, "recover", recovery)
            monkeypatch.setattr(engine._fallback, "recover", paid)
        with signed_in_scope(AfterCheck(connected) if connected else None):
            return await engine.scrape(PAGE, ScrapeOptions())


async def test_the_connected_read_answers_before_any_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = Spy()
    browser = FakeBrowser({PAGE: blocked(), _snapshot(): _doc(_snapshot(), markdown=BODY)})
    services = Services(captures={PAGE: RECENT})
    cache = StoreCache()
    result = await scrape(
        monkeypatch, browser, connected_browser(monkeypatch, spy), services=services, cache=cache
    )
    assert result.ok and result.tier == "connected_browser" and SIGNED_IN_TEXT in result.markdown
    assert READ in result.diagnostics.warnings and not result.cached
    assert result.diagnostics.egress == "connected_browser"
    assert spy.calls == [PAGE] and browser.calls == [PAGE]
    assert services.requests == []  # no archive was asked
    # The public block is remembered as it would have been; the signed-in page never is.
    assert [doc.status for doc in cache.puts] == ["blocked"]
    assert SIGNED_IN_TEXT not in cache.puts[0].model_dump_json()
    assert cache.puts[0].tier == "browser" and READ not in cache.puts[0].diagnostics.warnings


async def test_a_listed_site_goes_to_the_connected_browser_before_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The person listed the site for his own browser because the public readers fail there.
    # Recovery first cost about 7 s of every Amazon read before the connected read began
    # (2026-11-20), and had failed on each of them.
    order: list[str] = []
    spy = Spy()
    spy.order = order
    recovered = _doc(PAGE, markdown=BODY).model_copy(update={"tier": "browser_recovery"})
    result = await scrape(
        monkeypatch,
        FakeBrowser({PAGE: blocked()}),
        connected_browser(monkeypatch, spy),
        order=order,
        recovered=recovered,
    )
    assert result.ok and result.tier == "connected_browser"
    assert order == ["connected", "paid:ok"]  # recovery never ran


async def test_recovery_then_paid_follow_a_connected_tab_that_met_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    spy = Spy(
        Document(
            url=PAGE,
            final_url=PAGE,
            status="blocked",
            block=CHECK,
            tier="connected_browser",
            fetched_at=datetime.now(UTC),
        )
    )
    spy.order = order
    result = await scrape(
        monkeypatch,
        FakeBrowser({PAGE: blocked()}),
        connected_browser(monkeypatch, spy),
        order=order,
    )
    assert order == ["connected", "browser_recovery", "paid:blocked"]
    assert result.status == "blocked" and MET_CHECK in result.diagnostics.warnings


async def test_recovery_still_answers_when_no_profile_is_connected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    spy = Spy()
    spy.order = order
    recovered = _doc(PAGE, markdown=BODY).model_copy(update={"tier": "browser_recovery"})
    result = await scrape(
        monkeypatch,
        FakeBrowser({PAGE: blocked()}),
        connected_browser(monkeypatch, spy, connect=False),
        order=order,
        recovered=recovered,
    )
    assert result.ok and result.tier == "browser_recovery"
    assert spy.calls == [] and order == ["browser_recovery", "paid:ok"]
    # A recovered page needs no hint about connecting.
    assert UNAVAILABLE not in result.diagnostics.warnings


async def test_without_a_connection_the_ladder_is_main_plus_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = Spy()
    replies: list[Document] = []
    caches: list[StoreCache] = []
    for connected in (None, connected_browser(monkeypatch, spy, connect=False)):
        services, cache = Services(), StoreCache()
        replies.append(
            await scrape(
                monkeypatch,
                FakeBrowser({PAGE: blocked()}),
                connected,
                services=services,
                cache=cache,
                unlock_available=True,
            )
        )
        caches.append(cache)
        assert services.requests == [_availability(PAGE)]  # the copy is still asked
    main, listed = replies
    assert spy.calls == []
    assert caches[0].puts[0].model_dump(exclude={"fetched_at", "diagnostics"}) == caches[1].puts[
        0
    ].model_dump(exclude={"fetched_at", "diagnostics"})
    assert UNAVAILABLE not in caches[1].puts[0].diagnostics.warnings
    assert listed.diagnostics.warnings == (*main.diagnostics.warnings, UNAVAILABLE)
    assert main.block and listed.block and "hearth unlock" in main.block.suggestion
    assert listed.block.suggestion.startswith(main.block.suggestion + f" For {ORIGIN}: ")
    assert "Connect in the Hearth extension" in render_document(listed)
    assert listed.model_dump(exclude={"fetched_at", "diagnostics", "block"}) == main.model_dump(
        exclude={"fetched_at", "diagnostics", "block"}
    )


async def test_a_copy_still_answers_after_the_connected_tab_met_the_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = Spy(blocked().model_copy(update={"tier": "connected_browser"}))
    browser = FakeBrowser({PAGE: blocked(), _snapshot(): _doc(_snapshot(), markdown=BODY)})
    cache = StoreCache()
    result = await scrape(
        monkeypatch,
        browser,
        connected_browser(monkeypatch, spy),
        services=Services(captures={PAGE: RECENT}),
        cache=cache,
    )
    assert spy.calls == [PAGE]
    assert result.ok and "archived_copy" in result.diagnostics.warnings
    assert result.diagnostics.warnings[-1] == MET_CHECK
    assert MET_CHECK not in cache.puts[0].diagnostics.warnings


async def test_a_remembered_block_goes_to_the_connected_browser_not_the_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = Spy()
    browser = FakeBrowser({})
    cache = StoreCache(blocked())
    result = await scrape(monkeypatch, browser, connected_browser(monkeypatch, spy), cache=cache)
    assert result.ok and result.tier == "connected_browser"
    assert browser.calls == [] and spy.calls == [PAGE] and cache.puts == []

    # Not connected: the remembered block stands as on main, with the one line added.
    cache = StoreCache(blocked())
    result = await scrape(
        monkeypatch, browser, connected_browser(monkeypatch, Spy(), connect=False), cache=cache
    )
    assert result.status == "blocked" and result.cached and cache.puts == []
    assert result.diagnostics.warnings[-1] == UNAVAILABLE


@pytest.mark.parametrize("scope", ["batch", "crawl", "glance", "live_only", "retry_on_block"])
async def test_other_reads_stay_public_even_inside_the_scope(
    monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    spy = Spy()
    contexts = {
        "batch": lambda: request_scope("batch"),
        "crawl": lambda: request_scope("crawl"),
        "glance": glance,
        "live_only": live_only,
        "retry_on_block": nullcontext,
    }
    gate = RestrictedGate() if scope == "retry_on_block" else None
    with contexts[scope]():
        result = await scrape(
            monkeypatch,
            FakeBrowser({PAGE: blocked()}),
            connected_browser(monkeypatch, spy),
            gate=gate,
        )
    assert spy.calls == [] and result.status == "blocked"
    assert not {READ, UNAVAILABLE} & set(result.diagnostics.warnings)


async def test_no_scope_no_connected_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    result = await scrape(monkeypatch, FakeBrowser({PAGE: blocked()}), None)
    assert result.status == "blocked" and result.tier == "browser"
