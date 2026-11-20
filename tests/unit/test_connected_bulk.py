"""The single-scrape login grant must never turn bulk reads into signed-in requests."""

from pathlib import Path

import httpx
import pytest

from hearth.config import Settings
from hearth.connected_browser.protocol import Hello
from hearth.connected_browser.service import ConnectedBrowser
from hearth.models import BlockInfo, Document
from hearth.search import SearxngClient
from tests.support.fake_engine import FakeEngine, page
from tests.unit.test_review_service import service_client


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
