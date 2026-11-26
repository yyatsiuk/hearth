"""Exercise the daemon's connected read routes with the real public fetch ladder."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

import hearth.daemon.app as app_module
from hearth.cache import SQLiteCache
from hearth.config import PolicySettings, RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.direct import DirectClient
from hearth.models import Document, ScrapeOptions
from hearth.output import render_document
from hearth.policy import PolicyGate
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

    async with Engine(settings, gate=gate, cache=cache, passes=None) as engine:
        await engine.direct.close()
        engine.direct = DirectClient(engine.gate, transport=httpx.MockTransport(archive))
        monkeypatch.setattr(engine, "_browser_scrape", public)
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
            response = await http.post("/v1/batch", json={"cwd": "/", "urls": [PAGE]})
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
