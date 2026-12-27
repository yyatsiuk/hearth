"""Exercise the daemon's connected read routes with the real public fetch ladder."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest

import hearth.daemon.app as app_module
from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, RecoverySettings, Settings
from hearth.connected_browser.after_check import AutomaticRead
from hearth.connected_browser.protocol import Hello, SiteAccess
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine import Engine
from hearth.engine.direct.client import DirectClient
from hearth.models import Document, ScrapeOptions
from hearth.origin import normalize_origin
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
    _index,
    _snapshot,
)
from tests.unit.test_evidence_connected import QUESTION, TEXT, ask, tool

SIBLING = PAGE + "other"
OTHER = "https://other.example.org/"
RENDERED = "The public page is available again."


@asynccontextmanager
async def readers(
    monkeypatch: pytest.MonkeyPatch,
    *,
    archived: bool = False,
    chrome_blocked: bool = True,
    answers: list[Document] | None = None,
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
        if str(request.url) == PAGE + "guide.txt":
            response = httpx.Response(200, text=RENDERED)
        else:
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
                assert not automatic or after in {"check", "preferred", "login"}
                if archived and url == PAGE and not opened:
                    assert not services.requests, "The archive was asked before Chrome"
                opened.append(url)
                if answers:
                    return answers.pop(0)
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


def connected_page(url: str) -> Document:
    return _doc(url, markdown=TEXT).model_copy(update={"tier": "connected_browser"})


@pytest.mark.parametrize("archived", [False, True])
async def test_normal_retry_sees_new_chrome_session_then_prefers_it(
    monkeypatch: pytest.MonkeyPatch, archived: bool
) -> None:
    answers: list[Document] = []
    async with readers(monkeypatch, archived=archived, answers=answers) as (
        http,
        public,
        services,
        opened,
    ):
        first = await single(http)
        assert first.meta.get("read_instead") if archived else first.block
        answers.extend([connected_page(PAGE), connected_page(SIBLING)])
        retry = await single(http)
        assert retry.markdown == TEXT and not retry.cached
        later = await single(http, SIBLING)
        assert (
            later.markdown == TEXT and "connected_browser_preferred" in later.diagnostics.warnings
        )
        assert "connected_check_fallback" not in later.diagnostics.warnings
        assert opened == [PAGE, PAGE, SIBLING]
        assert public.calls == ([PAGE, _snapshot()] if archived else [PAGE, PAGE])
        looked_up = [_availability(PAGE)] if archived else [_availability(PAGE), _index(PAGE)]
        assert services.requests == looked_up
        if archived:
            answers.append(connected_page(PAGE))
            assert (await single(http)).markdown == TEXT


async def test_a_refusal_cannot_answer_an_unvisited_page(monkeypatch: pytest.MonkeyPatch) -> None:
    async with readers(monkeypatch) as (http, public, _, opened):
        assert (await single(http)).block
        public.pages[SIBLING] = _doc(SIBLING, markdown=RENDERED)
        assert (await single(http, SIBLING)).markdown == RENDERED
        assert public.calls == [PAGE, SIBLING] and opened == [PAGE]


async def test_preference_is_local_expires_and_respects_public(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    clock = loop.time
    elapsed = 0.0
    monkeypatch.setattr(loop, "time", lambda: clock() + elapsed)
    async with readers(monkeypatch, chrome_blocked=False) as (http, public, _, opened):
        await single(http)
        public.pages[SIBLING] = _doc(SIBLING, markdown=RENDERED)
        assert (await single(http, SIBLING, browser="public")).markdown == RENDERED
        assert (await single(http, OTHER)).markdown == TEXT
        elapsed = 1799
        assert (await single(http, SIBLING, fresh=True)).markdown == TEXT
        elapsed = 1800
        assert (await single(http, SIBLING)).markdown == RENDERED
        assert public.calls == [PAGE, SIBLING, OTHER, SIBLING]
        assert opened == [PAGE, OTHER, SIBLING]


async def test_failed_preference_tries_chrome_once_then_forgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, answers=[connected_page(PAGE)]) as (http, public, _, opened):
        assert (await single(http)).ok
        refused = await single(http, SIBLING)
        assert (
            refused.block and "connected_check_fallback_met_check" in refused.diagnostics.warnings
        )
        public.pages[PAGE] = _doc(PAGE, markdown=RENDERED)
        assert (await single(http)).markdown == RENDERED
        assert opened == [PAGE, SIBLING]
        assert public.calls == [PAGE, SIBLING, PAGE]


@pytest.mark.parametrize("public_reads_it", [True, False])
async def test_a_file_on_a_preferred_site_is_read_publicly_first(
    monkeypatch: pytest.MonkeyPatch, public_reads_it: bool
) -> None:
    file = _doc(SIBLING, "error").model_copy(
        update={
            "error": "Connected browser: unsupported_document",
            "tier": "connected_browser",
            "markdown": "",
            "block": None,
        }
    )
    answers = [connected_page(PAGE), file, connected_page(SIBLING), connected_page(PAGE)]
    if public_reads_it:
        del answers[2]
    async with readers(monkeypatch, answers=answers) as (http, public, _, opened):
        assert (await single(http)).ok
        if public_reads_it:
            public.pages[SIBLING] = _doc(SIBLING, markdown=RENDERED)
        report = await single(http, SIBLING)
        assert report.ok and (report.markdown == RENDERED) is public_reads_it
        assert opened == [PAGE, SIBLING] if public_reads_it else [PAGE, SIBLING, SIBLING]
        # The site stays preferred for its pages.
        assert (await single(http)).ok and opened[-1] == PAGE
        assert public.calls == [PAGE, SIBLING]


async def test_second_failure_keeps_the_labelled_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, services, opened):
        first = await single(http)
        again = await single(http)
    assert first.meta["read_instead"] == again.meta["read_instead"]
    assert "archived_copy" in again.diagnostics.warnings
    assert public.calls == [PAGE, _snapshot()] and opened == [PAGE, PAGE]
    assert services.requests == [_availability(PAGE)]


async def test_connected_rate_limit_stops_the_request(monkeypatch: pytest.MonkeyPatch) -> None:
    check = blocked().block
    assert check
    limit = check.model_copy(update={"kind": "rate_limited"})
    limited = _doc(SIBLING, "blocked", limit).model_copy(
        update={"tier": "connected_browser", "http_status": 429}
    )
    answers = [connected_page(PAGE), limited]
    async with readers(monkeypatch, answers=answers) as (http, public, services, opened):
        await single(http)
        result = await single(http, SIBLING)
        assert result.http_status == 429 and result.block == limit
        assert opened == [PAGE, SIBLING] and public.calls == [PAGE]
        assert not services.requests


@pytest.mark.parametrize("case", ["incomplete", "explicit", "cross_origin", "login"])
async def test_no_learning_from_unpaired_or_incomplete_reads(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    page = connected_page(PAGE)
    if case == "incomplete":
        page = page.model_copy(
            update={
                "diagnostics": page.diagnostics.model_copy(
                    update={"warnings": ("connected_browser_incomplete",)}
                )
            }
        )
    if case == "cross_origin":
        page = page.model_copy(update={"final_url": OTHER})
    async with readers(monkeypatch, answers=[page]) as (http, public, _, opened):
        if case == "login":
            check = blocked().block
            assert check
            wall = check.model_copy(update={"kind": "login_required"})
            public.pages[PAGE] = _doc(PAGE, "login_wall", wall).model_copy(
                update={"http_status": 401, "meta": {"login_evidence": "http_401"}}
            )
        await single(http, browser="connected" if case == "explicit" else "auto")
        public.pages[SIBLING] = _doc(SIBLING, markdown=RENDERED)
        assert (await single(http, SIBLING)).markdown == RENDERED
        assert opened == [PAGE] and public.calls[-1] == SIBLING


async def test_preference_leaves_files_and_public_cache_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True, chrome_blocked=False) as (
        http,
        public,
        _,
        opened,
    ):
        public.pages[SIBLING] = _doc(SIBLING, markdown=RENDERED)
        assert (await single(http, SIBLING)).markdown == RENDERED
        assert (await single(http)).markdown == TEXT
        cached = await single(http, SIBLING)
        assert cached.cached and cached.markdown == RENDERED
        file = await single(http, PAGE + "guide.txt")
        assert file.ok and RENDERED in file.markdown
        assert public.calls == [SIBLING, PAGE] and opened == [PAGE]


async def test_regrant_does_not_restore_a_previous_preference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(connected_any_site={"enabled": True})
    browser = ConnectedBrowser(PolicyGate(settings))
    session = browser.connect(Hello(version=1, connected=True, origins=()))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    origin = normalize_origin(PAGE)
    browser.preferences.remember(origin)
    pending = AutomaticRead(browser, PAGE)
    await browser.event(session, SiteAccess(type="site_access", all_hosts=False))
    await browser.event(session, SiteAccess(type="site_access", all_hosts=True))
    attempts: list[str] = []

    async def chrome(url: str, *args: object, **kwargs: object) -> Document:
        attempts.append(url)
        return connected_page(url)

    monkeypatch.setattr(browser, "scrape", chrome)
    for request in (pending, AutomaticRead(browser, PAGE)):
        deadline = asyncio.get_running_loop().time() + 15
        assert await request.before_public(PAGE, ScrapeOptions(), deadline) is None
    assert not attempts
