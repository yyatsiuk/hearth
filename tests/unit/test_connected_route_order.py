"""Exercise the daemon's connected read routes with the real public fetch ladder."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

import hearth.daemon.app as app_module
from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.policy.gate import PolicyGate
from tests.support.browser_read import install_browser_read
from tests.support.platform import ABSOLUTE_CWD
from tests.unit.engine.test_after_check_router import blocked
from tests.unit.engine.test_pr_direct_security import Peer
from tests.unit.engine.test_recovery_router import (
    BODY,
    PAGE,
    RECENT,
    FakeBrowser,
    Services,
    StoreCache,
    _availability,
    _doc,
    _snapshot,
)
from tests.unit.test_evidence_connected import QUESTION, TEXT, ask, tool

SIBLING = PAGE + "other"
OTHER = "https://other.example.org/"
RENDERED = "The public page is available again."


@asynccontextmanager
async def readers(
    monkeypatch: pytest.MonkeyPatch, *, archived: bool = False, chrome_blocked: bool = True
) -> AsyncIterator[tuple[httpx.AsyncClient, FakeBrowser, Services, list[str]]]:
    public = FakeBrowser(
        {
            url: blocked().model_copy(update={"url": url, "final_url": url})
            for url in (PAGE, SIBLING, OTHER)
        }
    )
    services = Services(captures={PAGE: RECENT} if archived else {})
    public.pages[_snapshot()] = _doc(_snapshot(), markdown=BODY)
    opened: list[str] = []
    settings = Settings(
        recovery=RecoverySettings(archive=True, open_copy=False),
        browser_recovery={"enabled": False},
        connected_any_site={"enabled": True},
        connected_browser={"allow_mcp": True},
        policy_defaults=PolicySettings(default_min_interval_s=0, default_jitter_s=0),
    )

    async def resolver(host: str) -> tuple[str, ...]:
        assert host in {"docs.example.org", "other.example.org", "archive.org", "web.archive.org"}
        return ("93.184.216.34",)

    gate = PolicyGate(settings, resolver=resolver)
    monkeypatch.setattr(app_module, "PolicyGate", lambda _: gate)
    cache = SQLiteCache() if archived else StoreCache()

    def archive(request: httpx.Request) -> httpx.Response:
        response = services(request)
        response.extensions["network_stream"] = Peer("93.184.216.34")
        return response

    async with Engine(
        settings,
        gate=gate,
        cache=cache,
        passes=None,
        direct=DirectClient(gate, transport=httpx.MockTransport(archive)),
    ) as engine:
        install_browser_read(monkeypatch, engine, public)
        async with tool(monkeypatch, engine) as (http, connected):

            async def chrome(
                url: str, options: ScrapeOptions, *, automatic: bool = False, after: str = "login"
            ) -> Document:
                assert not automatic or after == "check"
                if archived and url == PAGE:
                    assert not services.requests, "The archive was asked before Chrome"
                opened.append(url)
                if automatic and chrome_blocked:
                    return blocked().model_copy(
                        update={"url": url, "final_url": url, "tier": "connected_browser"}
                    )
                return _doc(url, markdown=TEXT).model_copy(update={"tier": "connected_browser"})

            monkeypatch.setattr(connected, "scrape", chrome)
            yield http, public, services, opened


async def single(
    http: httpx.AsyncClient, url: str = PAGE, *, browser: str = "auto", fresh: bool = False
) -> Document:
    response = await http.post(
        "/v1/scrape",
        json={"cwd": ABSOLUTE_CWD, "url": url, "browser": browser, "options": {"fresh": fresh}},
    )
    response.raise_for_status()
    return Document.model_validate(response.json())


@pytest.mark.parametrize("door", ["batch", "evidence"])
@pytest.mark.parametrize("chrome_blocked", [False, True])
async def test_bulk_chrome_runs_before_archive(
    monkeypatch: pytest.MonkeyPatch, door: str, chrome_blocked: bool
) -> None:
    async with readers(monkeypatch, archived=True, chrome_blocked=chrome_blocked) as (
        http,
        public,
        services,
        opened,
    ):
        if door == "batch":
            response = await http.post("/v1/batch", json={"cwd": ABSOLUTE_CWD, "urls": [PAGE]})
            response.raise_for_status()
            (row,) = response.json()
            text = render_document(Document.model_validate(row))
        else:
            question = (
                "How do I install the package and start the server?" if chrome_blocked else QUESTION
            )
            text = await ask(http, question=question, urls=[PAGE])
    assert opened == [PAGE]
    assert public.calls == ([PAGE, _snapshot()] if chrome_blocked else [PAGE])
    assert services.requests == ([_availability(PAGE)] if chrome_blocked else [])
    if chrome_blocked:
        label = "archived_copy" if door == "batch" else "copy https://"
        assert label in text and "web.archive.org" in text
    else:
        assert TEXT in text and "connected_browser" in text
        assert "web.archive.org" not in text


async def test_both_checks_shortcut_later_reads_of_the_same_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch) as (http, public, services, opened):
        first = await single(http)
        again = await single(http, SIBLING)
        await single(http, OTHER)
    assert first.block and again.block and again.block.kind == first.block.kind
    assert again.url == again.final_url == SIBLING
    text = render_document(again)
    assert "Both readers met a check here less than a minute ago" in text
    assert "Chrome" in text and f'Call unlock(url="{SIBLING}")' in text
    assert public.calls == opened == [PAGE, OTHER]
    assert services.requests == [_availability(PAGE), _availability(OTHER)]


@pytest.mark.parametrize("browser", ["auto", "connected"])
async def test_retry_overrides_memory_and_a_live_success_clears_it(
    monkeypatch: pytest.MonkeyPatch, browser: str
) -> None:
    async with readers(monkeypatch) as (http, public, _, opened):
        await single(http)
        remembered = await single(http, SIBLING)
        assert "Both readers met a check here" in render_document(remembered)
        public.pages[SIBLING] = _doc(SIBLING, markdown=RENDERED)
        success = await single(http, SIBLING, browser=browser, fresh=browser == "auto")
        await single(http)
    assert success.ok
    assert public.calls == ([PAGE, SIBLING, PAGE] if browser == "auto" else [PAGE, PAGE])
    assert opened == ([PAGE, PAGE] if browser == "auto" else [PAGE, SIBLING, PAGE])


async def test_the_origin_memory_expires_after_ten_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    loop = asyncio.get_running_loop()
    clock = loop.time
    elapsed = 0.0
    monkeypatch.setattr(loop, "time", lambda: clock() + elapsed)
    async with readers(monkeypatch) as (http, public, _, opened):
        await single(http)
        elapsed = 599
        again = await single(http, SIBLING)
        assert "9 minutes ago" in render_document(again)
        assert public.calls == opened == [PAGE]
        elapsed = 600
        await single(http, SIBLING)
    assert public.calls == opened == [PAGE, SIBLING]


async def test_remembered_check_keeps_the_labelled_archive_without_asking_for_it_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, services, opened):
        first = await single(http)
        again = await single(http)
    assert first.meta["read_instead"] == again.meta["read_instead"]
    assert "archived_copy" in again.diagnostics.warnings
    assert "Both readers met a check here" in render_document(again)
    assert public.calls == [PAGE, _snapshot()] and opened == [PAGE]
    assert services.requests == [_availability(PAGE)]
