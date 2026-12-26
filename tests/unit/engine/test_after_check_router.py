"""Where the person's own browser sits in the ladder after a visitor check.

Order after a blocked public read: browser recovery (when enabled), then the connected
browser for a listed site, then an open or archived copy, then paid recovery. The
connected step here is the production `AfterCheck` over a `ConnectedBrowser` whose read is
a spy, so nothing reaches Chrome or the network.
"""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from hearth.config import RecoverySettings, Settings
from hearth.connected_browser.after_check import READ, UNAVAILABLE, AfterCheck
from hearth.connected_browser.protocol import Hello, SiteAccess
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine import Engine
from hearth.engine.challenge.reader import RecoveryRead
from hearth.engine.direct.client import DirectClient
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.engine.ladder.signed_in import MET_CHECK, signed_in_scope
from hearth.models import BlockInfo, Diagnostics, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from hearth.reading import steps as read_steps
from hearth.request_context import glance, live_only, request_scope
from hearth.tools.caller import Surface, replying
from hearth.tools.sets import ToolSet
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import SchemeGate
from tests.support.platform import needs_connected_browser
from tests.support.shop_page import reading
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
    _index,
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
    gate = gate or PublicGate()
    async with Engine(
        settings,
        cache=cache or StoreCache(),
        gate=gate,
        passes=None,
        unlock_available=unlock_available,
        direct=DirectClient(gate, transport=httpx.MockTransport(services or Services())),
    ) as engine:
        install_browser_read(monkeypatch, engine, browser)
        if order is not None:

            async def recovery(
                document: Document, options: ScrapeOptions, deadline: float, keep_s: float = 0.0
            ) -> RecoveryRead | None:
                # A copy can follow this archived-copy-enabled page: its time is kept back.
                assert keep_s > 0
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


@needs_connected_browser
async def test_without_a_connection_the_ladder_is_main_plus_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Compare the two replies with equal measured durations for their independent reads.
    monkeypatch.setattr(read_steps, "time", SimpleNamespace(monotonic=lambda: 1.0))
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
        assert services.requests == [_availability(PAGE), _index(PAGE)]  # a copy is still sought
    main, listed = replies
    assert spy.calls == []
    assert caches[0].puts[0].model_dump(exclude={"fetched_at", "diagnostics"}) == caches[1].puts[
        0
    ].model_dump(exclude={"fetched_at", "diagnostics"})
    assert UNAVAILABLE not in caches[1].puts[0].diagnostics.warnings
    assert listed.diagnostics.warnings == (*main.diagnostics.warnings, UNAVAILABLE)
    assert main.block and listed.block and "hearth unlock" in main.block.suggestion
    assert listed.block.suggestion.startswith(main.block.suggestion + f" For {ORIGIN}: ")
    assert "Open Hearth from Chrome's extensions menu" in render_document(listed)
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


STREAM_ENDED = RuntimeError(f"Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at {PAGE}")


async def any_site_browser(monkeypatch: pytest.MonkeyPatch, spy: Spy) -> ConnectedBrowser:
    """Any-site mode with the profile connected: no origin list, no limits entry."""
    browser = ConnectedBrowser(PolicyGate(Settings(connected_any_site={"enabled": True})))
    session = browser.connect(Hello(version=1, connected=True))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    monkeypatch.setattr(browser, "scrape", spy)
    return browser


def shell() -> Document:
    warnings = (INCOMPLETE + "main content is still loading",)
    return _doc(PAGE, markdown="Loading").model_copy(
        update={"diagnostics": Diagnostics(warnings=warnings)}
    )


async def test_any_site_reads_a_page_whose_http2_stream_the_site_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-11-23: a shop ended the public reader's HTTP/2 stream on every product page and
    # served the same pages to the user's Chrome.
    spy, cache = Spy(), StoreCache()
    result = await scrape(
        monkeypatch,
        FakeBrowser({PAGE: STREAM_ENDED}),
        await any_site_browser(monkeypatch, spy),
        cache=cache,
    )
    assert result.ok and result.tier == "connected_browser" and SIGNED_IN_TEXT in result.markdown
    assert READ in result.diagnostics.warnings and spy.calls == [PAGE]
    # Only the public error is offered to the cache, which stores no error results.
    assert [doc.status for doc in cache.puts] == ["error"]
    assert SIGNED_IN_TEXT not in cache.puts[0].model_dump_json()


@pytest.mark.parametrize("any_site", [False, True])
async def test_other_network_failures_and_per_site_mode_stay_errors(
    monkeypatch: pytest.MonkeyPatch, any_site: bool
) -> None:
    spy = Spy()
    failure = RuntimeError(f"Page.goto: net::ERR_CONNECTION_TIMED_OUT at {PAGE}")
    connected = (
        await any_site_browser(monkeypatch, spy)
        if any_site
        else connected_browser(monkeypatch, spy)
    )
    result = await scrape(
        monkeypatch, FakeBrowser({PAGE: failure if any_site else STREAM_ENDED}), connected
    )
    assert result.status == "error" and spy.calls == []


async def test_any_site_reads_a_loading_shell_once_and_keeps_the_fuller_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-11-23: an airline page gave the public reader 6 words and the user's Chrome 1,681.
    spy = Spy()
    result = await scrape(
        monkeypatch, FakeBrowser({PAGE: shell()}), await any_site_browser(monkeypatch, spy)
    )
    assert result.tier == "connected_browser" and SIGNED_IN_TEXT in result.markdown
    assert spy.calls == [PAGE]
    # The user's browser showing no more than the shell leaves the public reading as it was.
    thin = Spy(shell().model_copy(update={"tier": "connected_browser"}))
    stands = await scrape(
        monkeypatch, FakeBrowser({PAGE: shell()}), await any_site_browser(monkeypatch, thin)
    )
    assert stands.tier == "browser" and stands.markdown == "Loading" and thin.calls == [PAGE]
    assert any(w.startswith(INCOMPLETE) for w in stands.diagnostics.warnings)
    # Per-site mode never sends a page that was read, however thin, to the profile.
    listed = Spy()
    await scrape(monkeypatch, FakeBrowser({PAGE: shell()}), connected_browser(monkeypatch, listed))
    assert listed.calls == []


def not_rendered() -> Document:
    return _doc(
        PAGE,
        "error",
        BlockInfo(
            kind="not_rendered",
            evidence="The page rendered no text: nothing readable was on screen.",
            suggestion="Open it in your own browser.",
        ),
    ).model_copy(update={"http_status": 200, "markdown": ""})


async def test_any_site_reads_a_page_that_drew_no_text_in_the_public_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-14 benchmark 3: the public reader's first result on 20 of 60 shop product
    # pages was `not_rendered`; Playwright, reading through the same signed-out Chrome
    # profile, answered 16 of those 20, including 9 of the 13 that hearth missed.
    spy = Spy()
    result = await scrape(
        monkeypatch, FakeBrowser({PAGE: not_rendered()}), await any_site_browser(monkeypatch, spy)
    )
    assert result.ok and result.tier == "connected_browser" and SIGNED_IN_TEXT in result.markdown
    assert READ in result.diagnostics.warnings and spy.calls == [PAGE]
    # Per-site mode keeps such a page on the public route, as with a loading shell.
    listed = Spy()
    stays = await scrape(
        monkeypatch, FakeBrowser({PAGE: not_rendered()}), connected_browser(monkeypatch, listed)
    )
    assert stays.status == "error" and listed.calls == []


@pytest.mark.parametrize(
    ("source", "tool_set", "instruction"),
    [("cli", "all", "run"), ("mcp", "small", "ask the user to run")],
)
async def test_puzzle_notice_is_terminal_even_for_a_listed_origin(
    monkeypatch: pytest.MonkeyPatch, source: Surface, tool_set: ToolSet, instruction: str
) -> None:
    wall = reading("<title>Captcha Interception</title><footer>© Example</footer>", url=PAGE)
    spy, services, order = Spy(), Services(captures={PAGE: RECENT}), list[str]()
    browser = FakeBrowser({PAGE: wall})
    result = await scrape(
        monkeypatch,
        browser,
        connected_browser(monkeypatch, spy),
        services=services,
        order=order,
        unlock_available=True,
    )
    with replying(source, "scrape", tool_set):
        reply = render_document(result)
    assert "Status: BLOCKED (verification_widget)" in reply
    assert reply.splitlines()[-1] == (
        "Next step: A person can pass this check once in a Chrome window hearth opens: "
        f"{instruction} `hearth unlock {PAGE}`, then retry once. Do not retry before that."
    )
    assert browser.calls == [PAGE] and order == [] and spy.calls == [] and services.requests == []
