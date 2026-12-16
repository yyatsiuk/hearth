"""Named evidence pages through the installed tool and the production AfterCheck."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

import hearth.daemon.app as app_module
from hearth.config import PolicySettings, Settings
from hearth.connected_browser.protocol import Hello, SiteAccess
from hearth.connected_browser.service import ConnectedBrowser, _Reviewed
from hearth.engine.extract.page_completeness import INCOMPLETE
from hearth.models import BlockInfo, Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.policy.gate import PolicyGate
from hearth.ports import ScrapeEngine
from hearth.tools.reply import Reply
from tests.support.fake_engine import FakeEngine, page
from tests.support.platform import ABSOLUTE_CWD

ORIGIN = "http://shop.example:8080"
URLS = tuple(f"{ORIGIN}/{letter}" for letter in "abcd")
QUESTION = "What metal is used in the lunar relay?"
TEXT = "The lunar relay is made of copper."


def block(url: str, kind: str = "waf_generic", status: int = 403) -> Document:
    return page(url).model_copy(
        update={
            "status": "blocked",
            "tier": "browser",
            "http_status": status,
            "markdown": "",
            "block": BlockInfo(kind=kind, evidence="Fixture refusal", suggestion="Check the page."),
        }
    )


class Spy:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.reading = False

    async def __call__(
        self, url: str, options: ScrapeOptions, *, automatic: bool, after: str = "login"
    ) -> Document:
        assert automatic and not self.reading
        assert options.timeout_s and options.timeout_s <= ScrapeOptions().budget_s
        self.calls.append(url)
        self.reading = True
        try:
            await asyncio.sleep(0)
            return page(url, text=TEXT).model_copy(update={"tier": "connected_browser"})
        finally:
            self.reading = False


@asynccontextmanager
async def tool(
    monkeypatch: pytest.MonkeyPatch,
    engine: ScrapeEngine,
    *,
    any_site: bool = True,
    mcp: bool = True,
    hourly: int = 30,
) -> AsyncIterator[tuple[httpx.AsyncClient, ConnectedBrowser]]:
    settings = Settings(
        policy_defaults=PolicySettings(allow_private_hosts=True),
        connected_any_site={"enabled": any_site, "per_origin_per_hour": hourly},
        connected_browser={"allow_mcp": mcp},
        connected_check_fallback={"origins": [ORIGIN]},
        connected_read_limits=[{"origin": ORIGIN}],
    )
    connected = ConnectedBrowser(PolicyGate(settings))
    session = connected.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    if any_site:
        await connected.event(session, SiteAccess(type="site_access", all_hosts=True))
    monkeypatch.setattr(app_module, "ConnectedBrowser", lambda _: connected)
    monkeypatch.setattr(app_module, "create_engine", lambda *_, **__: engine)
    monkeypatch.setattr(app_module, "configure_logging", lambda *_, **__: logging.getLogger("test"))
    app = app_module.create_app(settings, lambda: None)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as http,
    ):
        yield http, connected


async def ask(http: httpx.AsyncClient, *, failed: bool = False, **args: Any) -> str:
    response = await http.post(
        "/v1/reply/tools/evidence", json={"cwd": ABSOLUTE_CWD, "source": "mcp", "arguments": args}
    )
    response.raise_for_status()
    reply = Reply.model_validate(response.json())
    assert reply.failed is failed and reply.tool_error is failed, reply.text
    return reply.text


async def test_named_pages_get_two_serial_attempts_with_the_connected_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urls = URLS[:3]
    engine = FakeEngine({url: block(url) for url in urls})
    spy = Spy()
    async with tool(monkeypatch, engine) as (http, connected):
        monkeypatch.setattr(connected, "scrape", spy)
        text = await ask(http, question=QUESTION, urls=urls)
    assert spy.calls == list(urls[:2])
    assert TEXT in text and "connected_browser" in text
    assert "2 pages read" in text and "[3] shop.example blocked (waf_generic)" in text


@pytest.mark.parametrize(("any_site", "mcp"), [(False, True), (True, False)])
async def test_modes_that_keep_named_pages_public(
    monkeypatch: pytest.MonkeyPatch, any_site: bool, mcp: bool
) -> None:
    spy = Spy()
    url = URLS[0]
    async with tool(monkeypatch, FakeEngine({url: block(url)}), any_site=any_site, mcp=mcp) as (
        http,
        connected,
    ):
        monkeypatch.setattr(connected, "scrape", spy)
        text = await ask(http, failed=True, question=QUESTION, urls=[url])
        assert "0 pages read" in text and "waf_generic" in text and spy.calls == []


async def test_pages_found_by_search_stay_public(monkeypatch: pytest.MonkeyPatch) -> None:
    url = URLS[0]

    async def search(*_: object, **__: object) -> SearchResponse:
        return SearchResponse(query=QUESTION, results=(SearchResult(url=url, title="Fixture"),))

    monkeypatch.setattr(app_module.SearxngClient, "search", search)
    spy = Spy()
    async with tool(monkeypatch, FakeEngine({url: block(url)})) as (http, connected):
        monkeypatch.setattr(connected, "scrape", spy)
        text = await ask(http, question=QUESTION)
    assert "0 pages read" in text and "waf_generic" in text and spy.calls == []


async def test_rate_limits_stay_public_without_using_an_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limited, *urls = URLS
    engine = FakeEngine(
        {limited: block(limited, "rate_limited", 429), **{url: block(url) for url in urls}}
    )
    spy = Spy()
    async with tool(monkeypatch, engine) as (http, connected):
        monkeypatch.setattr(connected, "scrape", spy)
        text = await ask(http, question=QUESTION, urls=URLS)
    assert spy.calls == urls[:2]
    assert "rate_limited" in text and "2 pages read" in text


@pytest.mark.parametrize("result", ["login", "preview", "http_403", "http2", "shell"])
async def test_other_any_site_results_get_the_same_after_check(
    monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    url = URLS[0]
    document = page(url).model_copy(update={"tier": "browser", "http_status": 200})
    if result == "login":
        document = block(url, "login_required", 401).model_copy(
            update={"status": "login_wall", "meta": {"login_evidence": "http_401"}}
        )
    elif result == "preview":
        document = document.model_copy(
            update={"markdown": "The rest of this article is reserved for subscribers."}
        )
    elif result == "http_403":
        document = block(url, "http_403")
    elif result == "http2":
        document = block(url).model_copy(
            update={
                "status": "error",
                "http_status": None,
                "block": BlockInfo(
                    kind="network", evidence="ERR_HTTP2_PROTOCOL_ERROR", suggestion=""
                ),
            }
        )
    else:
        document = document.model_copy(
            update={
                "markdown": "Loading",
                "diagnostics": document.diagnostics.model_copy(
                    update={"warnings": (INCOMPLETE + "main content is still loading",)}
                ),
            }
        )
    spy = Spy()
    async with tool(monkeypatch, FakeEngine({url: document})) as (http, connected):
        monkeypatch.setattr(connected, "scrape", spy)
        text = await ask(http, question=QUESTION, urls=[url])
    assert spy.calls == [url] and TEXT in text and "connected_browser" in text


async def test_hourly_ceiling_is_shared_across_named_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = FakeEngine({url: block(url) for url in URLS})
    opened: list[str] = []
    async with tool(monkeypatch, engine, hourly=1) as (http, connected):
        # Spy below the quota check in ConnectedBrowser._dispatch, in place of the extension.
        def send(command: dict[str, object]) -> None:
            if command["type"] == "read":
                url = command["url"]
                assert isinstance(url, str) and connected._read
                opened.append(url)
                result = page(url, text=TEXT).model_copy(update={"tier": "connected_browser"})
                connected._read.result.set_result(_Reviewed(url, result))

        monkeypatch.setattr(connected, "_send", send)
        first = await ask(http, question=QUESTION, urls=[URLS[0]])
        second = await ask(http, failed=True, question=QUESTION, urls=[URLS[1]])
    assert opened == [URLS[0]]
    assert TEXT in first and "connected_browser" in first
    assert "0 pages read" in second and "waf_generic" in second


async def test_named_attempts_finish_inside_the_deadline_and_keep_the_public_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck, quick = URLS[:2]
    cancelled = asyncio.Event()
    engine = FakeEngine({stuck: block(stuck), quick: page(quick, text=TEXT)})

    async def wait(*_: object, **__: object) -> Document:
        try:
            await asyncio.Future()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    async with tool(monkeypatch, engine) as (http, connected):
        monkeypatch.setattr(connected, "scrape", wait)
        # A connected retry starts only when at least _MIN_READ_S remains. The production
        # floor is 3 s, which is why wait_s=4 spends about 3 s. The deadline cut itself
        # does not depend on that length.
        monkeypatch.setattr("hearth.connected_browser.after_check._MIN_READ_S", 0.15)
        monkeypatch.setattr("hearth.connected_browser.fallback._MIN_READ_S", 0.15)
        async with asyncio.timeout(2):
            text = await ask(http, question=QUESTION, urls=[stuck, quick], wait_s=1)
        assert cancelled.is_set()
    assert TEXT in text and "1 page read" in text
    assert "[1] shop.example blocked (waf_generic)" in text
