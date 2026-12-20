"""A caller's page counts, including child tasks, against an authored HTTP site."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import aclosing, asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest

from hearth.cache.store import SQLiteCache
from hearth.config import PolicySettings, Settings, hearth_home
from hearth.connected_browser.protocol import Capture, Hello, SiteAccess
from hearth.daemon import app as daemon
from hearth.daemon import batch
from hearth.daemon.batch_protocol import BATCH_REPLY_MEDIA
from hearth.engine.result import ScrapeResult
from hearth.library import sync
from hearth.library.lockfiles import Dependency
from hearth.models import BlockInfo, ScrapeOptions, SearchOptions, SearchResponse, SearchResult
from hearth.policy.gate import PolicyGate
from hearth.reading import journal as read_journal
from hearth.search.client import SearxngClient
from hearth.search.health import status as search_status
from tests.support.fake_engine import FakeEngine, page
from tests.support.site_server import fixture_site
from tests.unit.test_batch_deadline import QUEUED, URLS, MixedReads
from tests.unit.test_fallback_policy import public_dns
from tests.unit.test_fallback_router import Provider, Reader

MARKER = "PRIVATE-JOURNAL-MARKER"
ORIGIN = "https://example-forum.com"


@pytest.fixture(autouse=True)
def preserve_test_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    # Starting the daemon in this process must not replace pytest's root log handlers.
    monkeypatch.setattr(daemon, "configure_logging", lambda *args: logging.getLogger("hearth.test"))


@asynccontextmanager
async def client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = daemon.create_app(settings, lambda: None)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://hearth") as http,
    ):
        yield http


def rows() -> list[dict[str, Any]]:
    lines = [
        line
        for path in (hearth_home() / "logs" / "reads").glob("reads-*.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert all(MARKER not in line for line in lines)
    return [json.loads(line) for line in lines]


@pytest.fixture(scope="module")
def site() -> Iterator[str]:
    # Share only the loopback listener. Cache, journal and daemon belong to each case.
    with fixture_site() as origin:
        yield origin


@pytest.mark.parametrize(
    ("case", "count", "searches"),
    [
        ("scrape", 1, 0),
        ("batch_scrape", 3, 0),
        ("named_evidence", 2, 0),
        ("evidence", 2, 1),
        ("search", 2, 1),
        ("batch_search", 2, 2),
        ("map", 1, 0),
        ("crawl", 3, 0),
        ("library_sync", 2, 0),
    ],
)
async def test_page_count_and_initiating_tool(
    case: str, count: int, searches: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, site: str
) -> None:
    tool = "evidence" if case == "named_evidence" else case
    monkeypatch.setenv("HEARTH_ENGINE", "tests.support.http_engine:HttpEngine")
    settings = Settings(policy_defaults=PolicySettings(allow_private_hosts=True))
    now = asyncio.get_running_loop().time()

    async def advance(delay: float) -> None:
        nonlocal now
        now += delay
        await asyncio.sleep(0)

    monkeypatch.setattr(
        daemon,
        "PolicyGate",
        lambda settings: PolicyGate(settings, clock=lambda: now, sleep=advance),
    )
    urls = [site, site + "guide", site + "api"]

    async def listing(self: SearxngClient, query: str, *args: Any, **kwargs: Any) -> SearchResponse:
        # Only replace the engine listing. SearxngClient attaches the pages itself.
        return SearchResponse(
            query=query, results=tuple(SearchResult(url=u, title=MARKER) for u in urls)
        )

    async def plans(folder: Path, settings: Settings) -> list[sync.Plan]:
        return [sync.Plan(Dependency("pypi", "fixture", "1"), ((site + "guide", False),))]

    monkeypatch.setattr(SearxngClient, "_search", listing)
    monkeypatch.setattr(sync, "plan", plans)
    arguments = {
        "scrape": {"url": site},
        "batch_scrape": {"urls": urls},
        "named_evidence": {"question": MARKER, "urls": urls[:2], "pages": 2},
        "evidence": {"question": MARKER, "pages": 2},
        "search": {"query": MARKER, "scrape_top": 2},
        "batch_search": {"queries": [MARKER, MARKER + " second"], "scrape_top": 1},
        "map": {"url": site},
        "crawl": {"url": site, "out_dir": "crawl", "limit": 3, "max_depth": 1},
        "library_sync": {"project": str(tmp_path), "pages_each": 2},
    }
    headers = {"Accept": BATCH_REPLY_MEDIA} if tool == "batch_scrape" else {}
    async with client(settings) as http:
        response = await http.post(
            f"/v1/reply/tools/{tool}",
            json={"cwd": str(tmp_path), "source": "mcp", "arguments": arguments[case]},
            headers=headers,
        )
        response.raise_for_status()
        reply = json.loads(response.text.splitlines()[-1]) if headers else response.json()
        assert not reply["failed"] and not reply["tool_error"], reply
    journal = rows()
    assert [(r["host"], r["status"]) for r in journal if "host" in r] == [
        ("127.0.0.1", "ok")
    ] * count
    assert [(r["results"], r["status"]) for r in journal if "results" in r] == (
        [(3, "ok")] * searches
    )
    assert all((r["tool"], r["surface"]) == (tool, "mcp") for r in journal)


async def test_raw_legacy_scrape_records_only_hosts_even_on_a_redirect(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url = f"https://example-forum.com/{MARKER}?private={MARKER}#{MARKER}"
    final = f"https://other.example-forum.com/{MARKER}?q={MARKER}#{MARKER}"
    doc = page(url, text=MARKER).model_copy(update={"final_url": final, "title": MARKER})
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: FakeEngine({url: doc}))
    monkeypatch.setattr(
        daemon, "PolicyGate", lambda settings: PolicyGate(settings, resolver=public_dns)
    )
    async with client(Settings()) as http:
        response = await http.post(
            "/v1/scrape",
            headers={"X-Hearth-Client": MARKER, "X-Hearth-Pid": "1"},
            json={"url": url, "source": "mcp", "cwd": str(tmp_path / MARKER)},
        )
        assert response.json()["status"] == "ok"
    (row,) = rows()
    assert row["client"] == []  # ASGITransport supplies no Unix peer credentials.
    assert (row["host"], row["final_host"], row["surface"], row["tool"]) == (
        "example-forum.com",
        "other.example-forum.com",
        "mcp",
        "scrape",
    )


async def test_paid_recovery_and_cache_each_have_one_final_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = Provider()
    monkeypatch.setattr(
        daemon, "PolicyGate", lambda settings: PolicyGate(settings, resolver=public_dns)
    )
    monkeypatch.setattr(
        daemon,
        "create_engine",
        lambda settings, *, cache, gate: Reader(
            settings, cache=cache, gate=gate, fallback=provider
        ),
    )
    async with client(Settings(fallback={"firecrawl": {"enabled": True}})) as http:
        for cached in (False, True):
            response = await http.post(
                "/v1/scrape", json={"cwd": str(tmp_path), "url": Reader.final}
            )
            assert response.json()["cached"] is cached and response.json()["tier"] == "fallback"
    assert provider.calls == 1
    assert [(r["cached"], r["tier"], r["surface"], r["tool"]) for r in rows()] == [
        (cached, "fallback", "cli", "scrape") for cached in (False, True)
    ]


@pytest.mark.parametrize("mode", ["connected", "after_login", "in_ladder"])
async def test_personal_browser_returns_one_page_including_login_recovery(
    mode: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    url = ORIGIN + "/article"
    public = page(url).model_copy(
        update={
            "status": "login_wall",
            "http_status": 401,
            "meta": {"login_evidence": "http_401"},
            "block": BlockInfo(kind="login_required", evidence="401", suggestion="sign in"),
        }
    )
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: FakeEngine({url: public}))
    monkeypatch.setattr(
        daemon, "PolicyGate", lambda settings: PolicyGate(settings, resolver=public_dns)
    )
    settings = Settings(connected_browser={"login_fallback_origins": (ORIGIN,)})
    if mode == "in_ladder":

        class LoginReader(Reader):
            async def read_public(
                self, url: str, options: ScrapeOptions, deadline: float, retry_on_block: bool
            ) -> ScrapeResult:
                return ScrapeResult(public)

        monkeypatch.setattr(daemon, "create_engine", LoginReader)
        settings = Settings(connected_any_site={"enabled": True})
    service = daemon.Service(settings)
    monkeypatch.setattr(daemon, "Service", lambda _: service)
    session = service.connected.connect(Hello(version=1, connected=True, origins=(ORIGIN,)))
    if mode == "in_ladder":
        await service.connected.event(session, SiteAccess(type="site_access", all_hosts=True))
    async with client(settings) as http:
        snapshot = json.loads(
            await asyncio.to_thread(Path("tests/fixtures/own-article-cdp.json").read_text)
        )
        async with asyncio.timeout(5):
            post = asyncio.create_task(
                http.post(
                    "/v1/scrape",
                    json={
                        "cwd": str(tmp_path),
                        "url": url,
                        "browser": "connected" if mode == "connected" else "auto",
                    },
                )
            )
            command = await service.connected.next_command(session)
            assert command["type"] == "read"
            await service.connected.event(
                session,
                Capture(
                    id=command["id"],
                    url=url,
                    final_url=url,
                    http_status=200,
                    snapshot=snapshot,
                ),
            )
            result = (await post).json()
            assert result["tier"] == "connected_browser" and result["status"] == "ok"
    (row,) = rows()
    assert row["tier"] == "connected_browser" and row["host"] == "example-forum.com"


async def test_search_cache_hit_journals_each_returned_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A listing hit asks the page reader for each attachment. One page is already cached.
    first, second = ORIGIN + "/one", ORIGIN + "/two"
    options = SearchOptions(scrape_top=2, max_results=2)
    query = "fixture engines"
    listing = SearchResponse(
        query=query,
        results=(
            SearchResult(url=first, title=query),
            SearchResult(url=second, title=query),
        ),
    )
    await SQLiteCache().put_search(
        query, options, listing, status_of=search_status, endpoint=Settings().search.searxng_url
    )
    fake = FakeEngine(
        {first: page(first).model_copy(update={"cached": True}), second: page(second)}
    )
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: fake)
    monkeypatch.setattr(
        daemon, "PolicyGate", lambda settings: PolicyGate(settings, resolver=public_dns)
    )
    async with client(Settings()) as http:
        response = await http.post(
            "/v1/search",
            json={
                "cwd": str(tmp_path),
                "query": query,
                "options": options.model_dump(),
                "source": "mcp",
            },
        )
        assert response.json()["cached"] and all(
            r["document"]["status"] == "ok" for r in response.json()["results"]
        )
    assert sorted(fake.visited) == sorted((first, second))
    assert sorted(r["cached"] for r in rows() if "host" in r) == [False, True]
    assert [r["results"] for r in rows() if "results" in r] == [2]


async def test_offers_inventory_pages_include_artifact_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class Artifacts(FakeEngine):
        async def scrape_with_artifact(self, url: str, options: ScrapeOptions) -> ScrapeResult:
            self.visited.append(url)
            return ScrapeResult(page(url))

    engine = Artifacts()
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(
        daemon, "PolicyGate", lambda settings: PolicyGate(settings, resolver=public_dns)
    )
    async with client(Settings()) as http:
        response = await http.post(
            "/v1/reply/tools/offers",
            json={
                "cwd": str(tmp_path),
                "arguments": {"kind": "home_sale", "destination": "00000"},
                "source": "mcp",
            },
        )
        response.raise_for_status()
        assert not response.json()["tool_error"]
    assert engine.visited
    assert sorted((r["host"], r["tool"]) for r in rows()) == sorted(
        (urlsplit(url).hostname, "offers") for url in engine.visited
    )


async def test_journal_counts_batch_timeout_only_when_the_read_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The slow page reached the site. The other spent the entire window in a reader queue.
    monkeypatch.setattr(batch, "BATCH_LIMIT_S", 0.2)
    monkeypatch.setattr(daemon, "create_engine", lambda *args, **kwargs: MixedReads())
    monkeypatch.setattr(
        daemon, "PolicyGate", lambda settings: PolicyGate(settings, resolver=public_dns)
    )
    async with client(Settings()) as http:
        response = await http.post(
            "/v1/batch", json={"cwd": str(tmp_path), "urls": [URLS[1], QUEUED]}
        )
        response.raise_for_status()
        assert [doc["block"]["kind"] for doc in response.json()] == ["timeout", "not_started"]
    assert [(r["host"], r["status"], r["block"]) for r in rows()] == [
        ("slow.test", "error", "timeout")
    ]


async def test_closing_a_batch_stream_does_not_invent_a_timeout(tmp_path: Path) -> None:
    writer = read_journal.ReadJournal(tmp_path / "logs" / "reads")
    token = read_journal._caller.set(read_journal.Caller(writer, "cli", "batch_scrape", None, 0))
    running: batch.BatchTasks = set()
    body = batch.BatchRequest(cwd=str(tmp_path), urls=URLS[:2])
    try:
        async with aclosing(
            batch.batch_pages(MixedReads(), body, None, asyncio.get_running_loop().time(), running)
        ) as stream:
            index, doc = await anext(stream)
            assert index == 0 and doc.ok
        await asyncio.gather(*running, return_exceptions=True)
        await writer.drain()
    finally:
        read_journal._caller.reset(token)
    lines = next(writer.folder.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()
    assert [(row["host"], row["status"]) for row in map(json.loads, lines)] == [("fast.test", "ok")]
