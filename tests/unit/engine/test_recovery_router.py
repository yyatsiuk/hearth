"""Blocked and gone pages are answered from an open copy or an archived copy, labelled as such.

The original page is always read first. Every fake here validates what it receives and
counts requests; nothing reaches the network or opens a real page.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock
from urllib.parse import quote

import httpx
import pytest
from playwright.async_api import Error

from hearth.config import RecoverySettings, Settings
from hearth.engine import Engine
from hearth.engine.archive import routes
from hearth.engine.direct.client import DirectClient
from hearth.engine.ladder.sibling_refusals import SiblingRefused
from hearth.engine.ladder.signed_in import signed_in_scope
from hearth.engine.result import ScrapeResult
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.ports import Admission
from hearth.request_context import Job, glance, live_only, request_scope
from tests.support.browser_read import install_browser_read
from tests.support.engine_defaults import NullCache, SchemeGate
from tests.support.platform import SLOW_MACHINE
from tests.support.shop_page import reading

PAGE = "https://docs.example.org/en/latest/quickstart/"
PAPER = "https://dl.acm.org/doi/10.1145/1294261.1294281"
REPO = "https://repo.example.edu/item/7"
RECENT = "20261116170239"
OLD = "20190301000000"
CHALLENGE = BlockInfo(kind="cloudflare_challenge", evidence="Just a moment", suggestion="x")
GONE = BlockInfo(kind="http_404", evidence="HTTP 404", suggestion="x")
BODY = "Install the package, start the server and send a first request. " * 30


def _doc(
    url: str, status: str = "ok", block: BlockInfo | None = None, markdown: str = ""
) -> Document:
    return Document(
        url=url,
        final_url=url,
        status=status,  # type: ignore[arg-type]
        markdown=markdown,
        title="Quickstart" if status == "ok" else None,
        block=block,
        tier="browser",
        fetched_at=datetime.now(UTC),
    )


def _snapshot(timestamp: str = RECENT, original: str = PAGE) -> str:
    return f"https://web.archive.org/web/{timestamp}if_/{original}"


class Services:
    """The Internet Archive and OpenAlex, answering only the requests the routes may make."""

    def __init__(
        self,
        captures: dict[str, str] | None = None,
        works: dict[str, bytes] | None = None,
        archive_status: int = 200,
        index_status: int | None = None,
        available: bool = True,
    ) -> None:
        self.captures = captures or {}
        self.index_status = index_status or archive_status
        self.available = available
        self.works = works or {}
        self.archive_status = archive_status
        self.requests: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        # The honest client identity goes to every service.
        assert request.headers["user-agent"].startswith("hearth/"), request.headers
        assert request.method == "GET"
        self.requests.append(str(request.url))
        if request.url.host == "web.archive.org":
            assert request.url.path == "/cdx/search/cdx", request.url
            if self.index_status != 200:
                return httpx.Response(self.index_status, text="busy")
            page = request.url.params["url"]
            stamp = self.captures.get(page)
            rows = [["timestamp", "original"], [stamp, page]] if stamp else []
            return httpx.Response(200, json=rows)
        if request.url.host == "archive.org":
            assert request.url.path == "/wayback/available", request.url
            assert set(request.url.params) == {"url"}, request.url
            if self.archive_status != 200:
                return httpx.Response(self.archive_status, text="busy")
            page = request.url.params["url"]
            stamp = self.captures.get(page) if self.available else None
            closest = (
                {
                    "status": "200",
                    "available": True,
                    "url": f"http://web.archive.org/web/{stamp}/{page}",
                    "timestamp": stamp,
                }
                if stamp
                else None
            )
            snapshots = {"closest": closest} if closest else {}
            return httpx.Response(200, json={"url": page, "archived_snapshots": snapshots})
        if request.url.host == "api.openalex.org":
            assert request.url.path.startswith("/works/doi:"), request.url
            # A keyless single-entity lookup: no search, no filter, no contact address.
            assert not {"search", "filter", "mailto", "email"} & set(request.url.params)
            doi = request.url.path.removeprefix("/works/doi:")
            body = self.works.get(doi)
            return httpx.Response(200, content=body) if body else httpx.Response(404, json={})
        raise AssertionError(f"unexpected request {request.url}")


class FakeBrowser:
    """Answers only the pages a test names, records the order they were asked for."""

    def __init__(
        self, pages: dict[str, Document | Exception], delay: dict[str, float] | None = None
    ) -> None:
        self.pages = pages
        self.delay = delay or {}
        self.calls: list[str] = []

    async def __call__(
        self, url: str, options: ScrapeOptions, deadline: float, *, use_passes: bool = False
    ) -> ScrapeResult:
        # Recorded before the check: a route swallows its own failures, so an unexpected
        # read must still show up in `calls`.
        self.calls.append(url)
        assert url in self.pages, f"browser asked for {url}"
        await asyncio.sleep(self.delay.get(url, 0))
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return ScrapeResult(page)


class StoreCache:
    def __init__(self, stored: Document | None = None) -> None:
        self.stored = stored
        self.puts: list[Document] = []

    async def get(self, url: str, options: ScrapeOptions) -> Document | None:
        return self.stored

    async def put(self, url: str, options: ScrapeOptions, document: Document) -> None:
        self.puts.append(document)


class PublicGate(SchemeGate):
    """Admits URLs and, like the production gate, says whether one may leave the machine."""

    def __init__(self, public: bool = True) -> None:
        self.public = public
        self.disclosures: list[str] = []

    async def allows_fallback(self, url: str) -> Admission:
        self.disclosures.append(url)
        return (await self.allows(url)).model_copy(update={"allowed": self.public})


class RestrictedGate(PublicGate):
    """A host rule that forbids a second attempt after a block."""

    async def allows(self, url: str) -> Admission:
        admission = await super().allows(url)
        if "docs.example.org" in url:
            return admission.model_copy(update={"retry_on_block": False})
        return admission

    @asynccontextmanager
    async def slot(self, url: str) -> AsyncIterator[Admission]:
        yield await self.allows(url)


async def _scrape(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    services: Services,
    browser: FakeBrowser,
    *,
    recovery: RecoverySettings | None = None,
    cache: StoreCache | NullCache | None = None,
    gate: SchemeGate | None = None,
    timeout_s: float | None = None,
    unlock_available: bool = False,
) -> Document:
    # These tests are about copies after the ordinary read. The recovery browser, on by
    # default, comes between the two and has its own tests (test_browser_recovery_*).
    settings = Settings(
        recovery=recovery or RecoverySettings(), browser_recovery={"enabled": False}
    )
    # These tests are about copies. Without this, a blocked result would also carry the
    # unlock step on macOS and not on Linux; that step has its own tests (test_pass_use).
    gate = gate or PublicGate()
    async with Engine(
        settings,
        cache=cache or NullCache(),
        gate=gate,
        passes=None,
        unlock_available=unlock_available,
        direct=DirectClient(gate, transport=httpx.MockTransport(services)),
    ) as engine:
        install_browser_read(monkeypatch, engine, browser)
        return await engine.scrape(url, ScrapeOptions(timeout_s=timeout_s))


def _availability(url: str) -> str:
    return "https://archive.org/wayback/available?url=" + quote(url, safe="")


def _index(url: str) -> str:
    return (
        "https://web.archive.org/cdx/search/cdx?url="
        + quote(url, safe="")
        + "&output=json&fl=timestamp,original&filter=statuscode:200&limit=-1"
    )


async def test_a_blocked_page_is_answered_from_a_labelled_archived_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archived = _doc(
        _snapshot(),
        markdown=BODY
        + f"\n[Next](https://web.archive.org/web/{RECENT}/https://docs.example.org/b/)",
    ).model_copy(
        update={
            "meta": {"canonical": f"https://web.archive.org/web/{RECENT}/{PAGE}"},
            "links": (f"https://web.archive.org/web/{RECENT}/https://docs.example.org/b/",),
        }
    )
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE), _snapshot(): archived})
    services = Services(captures={PAGE: RECENT})
    result = await _scrape(monkeypatch, PAGE, services, browser)
    # The live page first, then exactly one archive question and one snapshot read.
    assert browser.calls == [PAGE, _snapshot()]
    assert services.requests == [_availability(PAGE)]
    assert result.status == "ok" and result.url == PAGE
    assert "archived_copy" in result.diagnostics.warnings
    assert result.final_url == f"https://web.archive.org/web/{RECENT}/{PAGE}"
    assert result.meta["read_instead"] == result.final_url
    assert result.meta["archived_at"] == "2026-11-16"
    assert result.meta["original_state"] == "is blocked (cloudflare_challenge)"
    assert "hearth unlock" not in render_document(result)  # unavailable on this fixture
    # The archive's rewritten links point back at the page's own URLs.
    assert "[Next](https://docs.example.org/b/)" in result.markdown
    assert "web.archive.org" not in result.markdown
    assert result.meta["canonical"] == PAGE
    assert result.links == ("https://docs.example.org/b/",)
    rendered = render_document(result)
    assert f"Read instead: {result.final_url}" in rendered
    assert "Archived copy, not the live page" in rendered and "2026-11-16" in rendered


async def test_a_gone_page_takes_an_old_copy_and_a_blocked_page_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gone = FakeBrowser(
        {PAGE: _doc(PAGE, "not_found", GONE), _snapshot(OLD): _doc(_snapshot(OLD), markdown=BODY)}
    )
    result = await _scrape(
        monkeypatch, PAGE, Services(captures={PAGE: OLD}), gone, unlock_available=True
    )
    assert result.status == "ok" and result.meta["archived_at"] == "2019-03-01"
    assert result.meta["original_state"] == "is gone (HTTP 404)"
    assert "hearth unlock" not in render_document(result)

    blocked = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    services = Services(captures={PAGE: OLD})
    result = await _scrape(monkeypatch, PAGE, services, blocked)
    # A live page that is only blocked has changed since; a copy this old is not offered.
    assert result.status == "blocked" and result.block == CHALLENGE
    assert blocked.calls == [PAGE] and len(services.requests) == 1


def _failing(status: int) -> Document:
    block = BlockInfo(kind="http_error", evidence=f"HTTP {status}", suggestion="Try later")
    return _doc(PAGE, "error", block).model_copy(update={"http_status": status})


@pytest.mark.parametrize("status", [500, 503, 522])
async def test_a_page_of_a_site_that_is_down_is_answered_from_a_recent_copy(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    pages = {PAGE: _failing(status), _snapshot(): _doc(_snapshot(), markdown=BODY)}
    result = await _scrape(monkeypatch, PAGE, Services(captures={PAGE: RECENT}), FakeBrowser(pages))
    assert result.status == "ok" and "archived_copy" in result.diagnostics.warnings
    assert f"while its server is failing (HTTP {status})" in render_document(result)
    # The site is expected back, so an old copy is no answer, as for a blocked page.
    services = Services(captures={PAGE: OLD})
    result = await _scrape(monkeypatch, PAGE, services, FakeBrowser({PAGE: _failing(status)}))
    assert result.status == "error" and result.block == _failing(status).block
    assert len(services.requests) == 1


@pytest.mark.parametrize(
    "copy",
    [
        _doc(_snapshot(), "blocked", CHALLENGE),
        _doc(
            _snapshot(),
            "not_found",
            BlockInfo(kind="error_page", evidence="Not found", suggestion="x"),
        ),
        _doc(_snapshot(), markdown="Just a moment"),  # ok but thin: a shell is never content
        # The archive redirected to another page of the site: not a copy of this URL.
        _doc(_snapshot(), markdown=BODY).model_copy(
            update={"final_url": _snapshot(original="https://docs.example.org/en/latest/")}
        ),
        _doc(_snapshot(), markdown=BODY).model_copy(update={"final_url": PAGE}),
    ],
    ids=["challenge", "not_found", "thin", "redirected_elsewhere", "left_archive"],
)
async def test_a_snapshot_that_is_not_the_page_is_refused(
    copy: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    if copy.markdown == "Just a moment":
        copy = copy.model_copy(
            update={
                "diagnostics": copy.diagnostics.model_copy(update={"warnings": ("thin_content",)})
            }
        )
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE), _snapshot(): copy})
    result = await _scrape(monkeypatch, PAGE, Services(captures={PAGE: RECENT}), browser)
    assert result.status == "blocked" and result.block == CHALLENGE
    assert "archived_copy" not in result.diagnostics.warnings


@pytest.mark.parametrize("archive_status", [503, 429])
async def test_an_archive_failure_returns_the_original_result(
    archive_status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    services = Services(captures={PAGE: RECENT}, archive_status=archive_status)
    result = await _scrape(monkeypatch, PAGE, services, browser)
    assert result.status == "blocked" and result.block == CHALLENGE
    # Each of the archive's two servers is asked once, and neither again.
    assert browser.calls == [PAGE]
    assert services.requests == [_availability(PAGE), _index(PAGE)]


@pytest.mark.parametrize("original", ["blocked", "not_found"])
async def test_a_copy_the_availability_api_does_not_name_is_found(
    original: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On 2026-12-24 the API said "no copy" of a page in 6 of 10 readings, minutes after naming it.
    block = CHALLENGE if original == "blocked" else GONE
    browser = FakeBrowser(
        {PAGE: _doc(PAGE, original, block), _snapshot(): _doc(_snapshot(), markdown=BODY)}
    )
    services = Services(captures={PAGE: RECENT}, available=False)
    result = await _scrape(monkeypatch, PAGE, services, browser)
    assert "archived_copy" in result.diagnostics.warnings
    assert services.requests == [_availability(PAGE), _index(PAGE)]


@pytest.mark.parametrize("status", [429, 503])
async def test_the_index_is_asked_when_the_availability_api_refuses(
    status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = FakeBrowser(
        {PAGE: _doc(PAGE, "not_found", GONE), _snapshot(): _doc(_snapshot(), markdown=BODY)}
    )
    services = Services(captures={PAGE: RECENT}, archive_status=status, index_status=200)
    result = await _scrape(monkeypatch, PAGE, services, browser)
    assert "archived_copy" in result.diagnostics.warnings
    assert services.requests == [_availability(PAGE), _index(PAGE)]


async def test_a_page_that_was_read_asks_neither_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    services = Services(captures={PAGE: RECENT})
    result = await _scrape(
        monkeypatch, PAGE, services, FakeBrowser({PAGE: _doc(PAGE, markdown=BODY)})
    )
    assert result.ok and services.requests == []


async def test_the_index_does_not_wait_for_an_api_that_is_slow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "_HEAD_START_S", 0.01)
    asked: list[str] = []
    left: list[str] = []

    async def lookup(endpoint: str) -> bytes:
        asked.append(endpoint)
        if endpoint == _index(PAGE):
            return json.dumps([["timestamp", "original"], ["20261116170239", PAGE]]).encode()
        try:
            await asyncio.Event().wait()
        finally:
            left.append(endpoint)
        return b""

    async with asyncio.timeout(routes._LOOKUP_S / 2):
        snapshot = await routes._snapshot(PAGE, lookup)
    assert snapshot is not None and snapshot.timestamp == "20261116170239"
    assert asked == [_availability(PAGE), _index(PAGE)]
    assert left == [_availability(PAGE)]  # Its request was closed, not left running.


async def test_a_lookup_that_does_not_answer_leaves_time_for_the_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "_LOOKUP_S", 0.05 * SLOW_MACHINE)
    asked: list[str] = []

    async def lookup(url: str) -> bytes:
        asked.append(url)
        if url == _availability(PAGE):
            await asyncio.sleep(30)
        return json.dumps([["timestamp", "original"], [RECENT, PAGE]]).encode()

    async def read(url: str) -> Document:
        return _doc(url, markdown=BODY)

    copy = await routes.archived_copy(
        PAGE, _doc(PAGE, "not_found", GONE), lookup, read, RecoverySettings()
    )
    assert copy is not None and copy.final_url == f"https://web.archive.org/web/{RECENT}/{PAGE}"
    assert asked == [_availability(PAGE), _index(PAGE)]


async def test_a_route_that_runs_out_of_time_returns_the_original_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = FakeBrowser(
        {PAGE: _doc(PAGE, "blocked", CHALLENGE), _snapshot(): _doc(_snapshot(), markdown=BODY)},
        delay={_snapshot(): 10.0},
    )
    result = await _scrape(
        monkeypatch,
        PAGE,
        Services(captures={PAGE: RECENT}),
        browser,
        timeout_s=0.75 * SLOW_MACHINE,
        recovery=RecoverySettings(min_time_s=0.05),
    )
    assert browser.calls == [PAGE, _snapshot()]  # The copy actually started before expiring.
    # Not a timeout error: the blocked page is still the answer.
    assert result.status == "blocked" and result.block == CHALLENGE


@pytest.mark.parametrize("explicit", [False, True])
async def test_a_copy_that_cannot_fit_in_the_deadline_is_not_started(
    monkeypatch: pytest.MonkeyPatch,
    explicit: bool,
) -> None:
    # One budget (docs/DESIGN.md section 5): the routes run inside the read's own deadline,
    # with or without a caller's limit. Shrink the ordinary default to keep this short.
    if not explicit:
        monkeypatch.setattr(ScrapeOptions, "budget_s", property(lambda self: 0.85))
    browser = FakeBrowser(
        {PAGE: _doc(PAGE, "blocked", CHALLENGE), _snapshot(): _doc(_snapshot(), markdown=BODY)},
        delay={PAGE: 0.2, _snapshot(): 1.0},
    )
    services = Services(captures={PAGE: RECENT})
    started = asyncio.get_running_loop().time()
    result = await _scrape(
        monkeypatch,
        PAGE,
        services,
        browser,
        timeout_s=0.85 if explicit else None,
        recovery=RecoverySettings(min_time_s=0.25),
    )
    assert asyncio.get_running_loop().time() - started < 1.05
    assert result.status == "blocked" and browser.calls == [PAGE] and not services.requests
    assert "copy_skipped_deadline" in result.diagnostics.warnings
    assert "Not tried in the time left: an open or archived copy." in render_document(result)


@pytest.mark.parametrize(
    "original",
    [
        _doc(
            PAGE, "login_wall", BlockInfo(kind="login_required", evidence="Sign in", suggestion="x")
        ),
        _doc(PAGE, "blocked", BlockInfo(kind="rate_limited", evidence="HTTP 429", suggestion="x")),
        _doc(PAGE, "error", BlockInfo(kind="tls", evidence="certificate", suggestion="x")),
        _failing(400),
        _doc(PAGE, markdown=BODY),
    ],
    ids=["login_wall", "rate_limited", "tls_error", "request_refused", "ok"],
)
async def test_other_outcomes_never_ask_an_archive(
    original: Document, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = Services(captures={PAGE: RECENT})
    result = await _scrape(monkeypatch, PAGE, services, FakeBrowser({PAGE: original}))
    assert services.requests == []
    assert result.status == original.status


async def test_a_host_rule_against_retries_keeps_the_original_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = Services(captures={PAGE: RECENT})
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    result = await _scrape(monkeypatch, PAGE, services, browser, gate=RestrictedGate())
    assert result.status == "blocked" and services.requests == []


async def test_the_routes_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    services = Services(captures={PAGE: RECENT})
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    off = RecoverySettings(archive=False, open_copy=False)
    result = await _scrape(monkeypatch, PAGE, services, browser, recovery=off)
    assert result.status == "blocked" and services.requests == []


def test_both_routes_are_on_by_default() -> None:
    assert RecoverySettings().archive and RecoverySettings().open_copy


async def test_a_host_that_does_not_resolve_is_answered_from_the_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    browser = FakeBrowser(
        {
            PAGE: Error(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {PAGE}"),
            _snapshot(): _doc(_snapshot(), markdown=BODY),
        }
    )
    result = await _scrape(monkeypatch, PAGE, Services(captures={PAGE: RECENT}), browser)
    assert result.status == "ok" and "archived_copy" in result.diagnostics.warnings
    assert result.meta["original_state"] == "is gone (the host name does not resolve)"


async def test_dns_failure_propagates_when_no_copy_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure = Error("net::ERR_NAME_NOT_RESOLVED")
    services = Services()
    gate = PublicGate()
    options = ScrapeOptions()
    async with Engine(
        Settings(recovery=RecoverySettings(archive=True, open_copy=False)),
        gate=gate,
        direct=DirectClient(gate, transport=httpx.MockTransport(services)),
    ) as engine:
        install_browser_read(monkeypatch, engine, FakeBrowser({PAGE: failure}))
        with pytest.raises(Error) as raised:
            await engine.page_recovery.live(PAGE, options, time.monotonic() + 30, True, options)
    assert raised.value is failure
    assert services.requests == [_availability(PAGE), _index(PAGE)]


async def test_sibling_refusal_propagates_without_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    failure = SiblingRefused(_doc(PAGE, "blocked", CHALLENGE))
    owner = AsyncMock(return_value=None)
    options = ScrapeOptions()
    async with Engine(cache=NullCache(), gate=SchemeGate(), passes=None) as engine:
        monkeypatch.setattr(engine.public, "read", AsyncMock(side_effect=failure))
        with signed_in_scope(owner), pytest.raises(SiblingRefused) as raised:
            await engine.page_recovery.live(PAGE, options, time.monotonic() + 30, True, options)
    assert raised.value is failure
    owner.assert_not_awaited()


async def test_a_cached_block_is_still_answered_without_reading_the_page_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = StoreCache(_doc(PAGE, "blocked", CHALLENGE))
    browser = FakeBrowser({_snapshot(): _doc(_snapshot(), markdown=BODY)})
    result = await _scrape(
        monkeypatch, PAGE, Services(captures={PAGE: RECENT}), browser, cache=cache
    )
    assert browser.calls == [_snapshot()]
    assert result.status == "ok" and "archived_copy" in result.diagnostics.warnings
    assert [d.status for d in cache.puts] == ["ok"]


def _work(*locations: dict[str, object]) -> bytes:
    return json.dumps(
        {
            "id": "https://openalex.org/W1",
            "doi": "https://doi.org/10.1145/1294261.1294281",
            "title": "Dynamo: Amazon's highly available key-value store",
            "type": "article",
            "locations": list(locations),
        }
    ).encode()


async def test_a_blocked_paper_is_answered_from_an_open_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work = _work(
        {"is_oa": True, "landing_page_url": "https://doi.org/10.1145/1294261.1294281"},
        {
            "is_oa": True,
            "landing_page_url": REPO,
            "version": "acceptedVersion",
            "source": {"display_name": "Repo", "type": "repository"},
        },
    )
    services = Services(works={"10.1145/1294261.1294281": work})
    copy = _doc(REPO, markdown=BODY).model_copy(update={"title": "Dynamo"})
    browser = FakeBrowser({PAPER: _doc(PAPER, "blocked", CHALLENGE), REPO: copy})
    result = await _scrape(monkeypatch, PAPER, services, browser)
    assert browser.calls == [PAPER, REPO]
    assert [r.split("?")[0] for r in services.requests] == [
        "https://api.openalex.org/works/doi:10.1145/1294261.1294281"
    ]
    assert result.status == "ok" and result.url == PAPER and result.final_url == REPO
    assert "open_copy" in result.diagnostics.warnings
    assert result.meta["read_instead"] == REPO
    assert result.meta["identifier"] == "doi:10.1145/1294261.1294281"
    assert result.meta["copy_version"] == "acceptedVersion"
    rendered = render_document(result)
    assert f"Read instead: {REPO}" in rendered and "Open copy" in rendered


async def test_a_paper_without_an_open_copy_goes_to_the_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = Services(
        captures={PAPER: RECENT},
        works={"10.1145/1294261.1294281": _work({"is_oa": False, "landing_page_url": REPO})},
    )
    snapshot = _snapshot(original=PAPER)
    browser = FakeBrowser(
        {PAPER: _doc(PAPER, "blocked", CHALLENGE), snapshot: _doc(snapshot, markdown=BODY)}
    )
    result = await _scrape(monkeypatch, PAPER, services, browser)
    assert browser.calls == [PAPER, snapshot]
    assert len(services.requests) == 2
    assert "archived_copy" in result.diagnostics.warnings
    assert "open_copy" not in result.diagnostics.warnings


@pytest.mark.parametrize("job", ["crawl", "eval"])
async def test_crawls_and_evals_read_only_the_live_site(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A crawl mirrors the live site and an eval measures the reader; a copy would mislead both.
    services = Services(captures={PAGE: RECENT})
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    with request_scope(job):
        result = await _scrape(monkeypatch, PAGE, services, browser)
    assert result.status == "blocked" and services.requests == []


async def test_a_read_marked_live_only_takes_no_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    # A deep search reads pages only to order them, within seconds (hearth.search.deep).
    services = Services(captures={PAGE: RECENT})
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    with live_only():
        result = await _scrape(monkeypatch, PAGE, services, browser)
    assert result.status == "blocked" and services.requests == []


async def test_a_page_on_a_private_address_is_never_sent_to_an_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = Services(captures={PAGE: RECENT})
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    gate = PublicGate(public=False)
    result = await _scrape(monkeypatch, PAGE, services, browser, gate=gate)
    assert gate.disclosures == [PAGE]
    assert result.status == "blocked" and services.requests == []


async def test_a_gate_that_cannot_judge_disclosure_never_sends_a_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = Services(captures={PAGE: RECENT})
    browser = FakeBrowser({PAGE: _doc(PAGE, "blocked", CHALLENGE)})
    result = await _scrape(monkeypatch, PAGE, services, browser, gate=SchemeGate())
    assert result.status == "blocked" and services.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "https://s3.amazonaws.com/bucket/sample?X-Amz-Credential=AKIA&X-Amz-Signature=ab",
        "https://docs.example.org/page?token=abc",
        "https://docs.example.org/page?api_key=abc",
        "https://user:pass@docs.example.org/page",
    ],
)
async def test_a_url_carrying_a_credential_is_never_sent_to_an_archive(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    services = Services(captures={url: RECENT})
    browser = FakeBrowser({url: _doc(url, "blocked", CHALLENGE)})
    result = await _scrape(monkeypatch, url, services, browser)
    assert result.status != "ok" and services.requests == []


@pytest.mark.parametrize(
    ("host", "sent"),
    [("gone.example.org", True), ("wiki.corp", False), ("intranet", False), ("db.internal", False)],
)
async def test_a_host_that_does_not_resolve_is_sent_only_with_a_public_name(
    host: str, sent: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"https://{host}/page"
    snapshot = _snapshot(original=url)
    browser = FakeBrowser(
        {
            url: Error(f"Page.goto: net::ERR_NAME_NOT_RESOLVED at {url}"),
            snapshot: _doc(snapshot, markdown=BODY),
        }
    )
    services = Services(captures={url: RECENT})
    # The name does not resolve, so the address check cannot pass; the name decides.
    result = await _scrape(monkeypatch, url, services, browser, gate=PublicGate(public=False))
    assert (services.requests != []) is sent
    assert (result.status == "ok") is sent


async def test_a_glance_is_not_written_to_the_page_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    # A glance skips the scroll pass, so it can hold less than the page: a later scrape of
    # the same URL must read the page, not be served the glance.
    browser = FakeBrowser({PAGE: _doc(PAGE, markdown="What the page shows at the top.")})
    cache = StoreCache()
    with glance():
        glanced = await _scrape(monkeypatch, PAGE, Services(), browser, cache=cache)
    assert glanced.ok and cache.puts == []
    read = await _scrape(monkeypatch, PAGE, Services(), browser, cache=cache)
    assert read.ok and len(cache.puts) == 1


@pytest.mark.parametrize("has_price", [False, True])
async def test_archive_shows_product_facts_at_capture_and_live_unlock(monkeypatch, has_price):
    url = "https://www.amazon.com/dp/B000000001"
    capture = _snapshot(original=url)
    body = '<main><h1 id="productTitle">Desk lamp</h1><div id="availability">In stock</div>'
    if has_price:
        body += '<div id="corePrice_feature_div"><span class="a-offscreen">$24.00</span></div>'
    else:
        body += "<p>To see product details, add this item to your cart.</p>"
    archived = reading(body + f"<p>{BODY}</p></main>", url=capture)
    browser = FakeBrowser({url: _doc(url, "blocked", CHALLENGE), capture: archived})
    services = Services(captures={url: RECENT})
    doc = await _scrape(monkeypatch, url, services, browser, unlock_available=True)
    assert services.requests == [_availability(url)] and browser.calls == [url, capture]
    assert "archived_copy" in doc.diagnostics.warnings
    assert f'To read the live page, call unlock(url="{url}")' in render_document(doc)
    assert "Amazon product page" in doc.meta["product_source"]
    assert "**Availability** In stock (as of 2026-11-16)" in doc.markdown
    assert ("product_price_missing" in doc.diagnostics.warnings) is not has_price
    if has_price:
        assert "**Price** $24.00 (as of 2026-11-16)" in doc.markdown


@pytest.mark.parametrize("cached", [False, True])
async def test_interactive_verification_ends_the_read(
    monkeypatch: pytest.MonkeyPatch, cached: bool
) -> None:
    wall = _doc(
        PAGE,
        "blocked",
        BlockInfo(
            kind="verification_widget", evidence="Complete the puzzle.", suggestion="Open the page."
        ),
    )
    services = Services({PAGE: RECENT})
    browser = FakeBrowser({PAGE: wall})
    result = await _scrape(
        monkeypatch, PAGE, services, browser, cache=StoreCache(wall if cached else None)
    )
    assert result.status == "blocked" and result.block == wall.block
    assert browser.calls == ([] if cached else [PAGE])
    assert services.requests == []
