"""The single-scrape login and visitor-check grants never turn bulk reads into signed-in ones."""

import asyncio
from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.connected_browser.protocol import Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.engine.ladder.signed_in import after_check
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.search.client import SearxngClient
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_batch_output_files import service_client

ENDPOINTS = (
    ("batch", lambda url: {"urls": [url]}),
    (
        "crawl",
        lambda url: {
            "url": url,
            "out_dir": "crawl",
            "options": {"respect_robots": False, "limit": 1},
        },
    ),
    (
        "search",
        lambda url: {"query": "product", "options": {"engines": "fixture", "scrape_top": 1}},
    ),
    ("evidence-read", lambda url: {"urls": [url], "pages": 1}),
)


class CheckingEngine(FakeEngine):
    """A public engine whose pages meet a visitor check; it asks the connected step the
    way the router does (engine/router.py `_signed_in`) whenever a read carries one."""

    def __init__(self, pages: dict[str, Document]) -> None:
        super().__init__(pages)
        self.offered: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        public = await super().scrape(url, options)
        read = after_check.get()
        if read is None:
            return public
        self.offered.append(url)
        deadline = asyncio.get_running_loop().time() + 20
        outcome = await read(url, options or ScrapeOptions(), public, deadline)
        return outcome.document if outcome and outcome.document else public


async def test_public_and_bulk_routes_keep_a_granted_site_public(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    origin = "http://127.0.0.1:17080"
    url = origin + "/products/blue"
    settings = Settings(
        connected_browser={"allow_mcp": True, "login_fallback_origins": [origin]},
        connected_read_limits=[{"origin": origin, "path_prefixes": ["/products"]}],
        policy_defaults={"allow_private_hosts": True},
    )
    login = page(url, text="").model_copy(
        update={
            "status": "login_wall",
            "http_status": 401,
            "meta": {"login_evidence": "http_401"},
            "block": BlockInfo(kind="login_required", evidence="401", suggestion="Sign in"),
        }
    )
    public = FakeEngine({url: login})
    private_calls = []

    async def connected(self, url, options, **kwargs) -> Document:
        private_calls.append(url)
        return page(url, text="Private session response")

    def search_result(request: httpx.Request) -> httpx.Response:
        assert request.url.params["engines"] == "fixture"
        return httpx.Response(200, json={"results": [{"title": "Product", "url": url}]})

    def search_client(*args, **kwargs) -> SearxngClient:
        return SearxngClient(*args, **kwargs, transport=httpx.MockTransport(search_result))

    monkeypatch.setattr(ConnectedBrowser, "scrape", connected)
    monkeypatch.setattr("hearth.daemon.app.SearxngClient", search_client)
    async with service_client(monkeypatch, tmp_path, public, settings) as client:
        granted = await client.post(
            "/v1/browser/connect",
            json=Hello(version=1, connected=True, origins=(origin,)).model_dump(),
        )
        granted.raise_for_status()
        for endpoint, arguments in [
            ("scrape", {"url": url, "browser": "public"}),
            ("batch", {"urls": [url]}),
            (
                "crawl",
                {"url": url, "out_dir": "crawl", "options": {"respect_robots": False, "limit": 1}},
            ),
            ("search", {"query": "product", "options": {"engines": "fixture", "scrape_top": 1}}),
            ("evidence-read", {"urls": [url], "pages": 1}),
        ]:
            public.visited.clear()
            reply = await client.post("/v1/" + endpoint, json={"cwd": str(tmp_path), **arguments})
            reply.raise_for_status()
            assert public.visited == [url], endpoint
            assert not private_calls and "Private session response" not in reply.text, endpoint
        # A positive control makes the spy meaningful: this same single-scrape wall qualifies.
        ordinary = await client.post(
            "/v1/scrape", json={"cwd": str(tmp_path), "url": url, "browser": "auto"}
        )
        ordinary.raise_for_status()
        assert private_calls == [url]


def _search_client(url: str):  # type: ignore[no-untyped-def]
    def search_result(request: httpx.Request) -> httpx.Response:
        assert request.url.params["engines"] == "fixture"
        return httpx.Response(200, json={"results": [{"title": "Product", "url": url}]})

    def search_client(*args, **kwargs) -> SearxngClient:  # type: ignore[no-untyped-def]
        return SearxngClient(*args, **kwargs, transport=httpx.MockTransport(search_result))

    return search_client


@pytest.mark.parametrize(
    ("source", "choice", "allow_mcp", "reads"),
    [
        ("cli", "auto", False, True),  # the positive control
        ("mcp", "auto", True, True),
        ("cli", "public", True, False),
        ("mcp", "public", True, False),
        ("mcp", "auto", False, False),
    ],
)
async def test_visitor_check_fallback_only_for_an_ordinary_single_scrape(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: str,
    choice: str,
    allow_mcp: bool,
    reads: bool,
) -> None:
    origin = "http://127.0.0.1:17080"
    url = origin + "/products/blue"
    settings = Settings(
        connected_browser={"allow_mcp": allow_mcp},
        connected_check_fallback={"origins": [origin]},
        connected_read_limits=[{"origin": origin, "path_prefixes": ["/products"]}],
        policy_defaults={"allow_private_hosts": True},
    )
    check = page(url, text="").model_copy(
        update={
            "status": "blocked",
            "http_status": 200,
            "block": BlockInfo(kind="waf_generic", evidence="Press", suggestion="Pass it"),
        }
    )
    public = CheckingEngine({url: check})
    private_calls: list[tuple[str, str]] = []

    async def connected(self, url, options, *, automatic=False, after="login") -> Document:  # type: ignore[no-untyped-def]
        private_calls.append((url, after))
        return page(url, text="Private session response").model_copy(
            update={"tier": "connected_browser"}
        )

    monkeypatch.setattr(ConnectedBrowser, "scrape", connected)
    monkeypatch.setattr("hearth.daemon.app.SearxngClient", _search_client(url))
    async with service_client(monkeypatch, tmp_path, public, settings) as client:
        granted = await client.post(
            "/v1/browser/connect",
            json=Hello(version=1, connected=True, origins=(origin,)).model_dump(),
        )
        granted.raise_for_status()
        for endpoint, arguments in ENDPOINTS:
            public.visited.clear()
            reply = await client.post(
                "/v1/" + endpoint, json={"cwd": str(tmp_path), **arguments(url)}
            )
            reply.raise_for_status()
            assert public.visited == [url], endpoint
            assert not public.offered and not private_calls, endpoint
            assert "Private session response" not in reply.text, endpoint
        reply = await client.post(
            "/v1/scrape",
            json={"cwd": str(tmp_path), "url": url, "browser": choice, "source": source},
        )
        reply.raise_for_status()
        assert private_calls == ([(url, "check")] if reads else [])
        assert reply.json()["status"] == ("ok" if reads else "blocked")
