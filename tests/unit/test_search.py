import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import Document, ScrapeOptions, SearchOptions
from hearth.search import SearxngClient
from hearth.search.parsing import routed_options
from tests.support.fake_engine import FakeEngine, page


async def test_routing_dedup_health_and_scrape_top() -> None:
    seen: list[httpx.Request] = []
    lists = {
        "a": [{"title": "low", "url": "https://EXAMPLE.com/a?utm_source=x"}],
        "b": [
            {
                "title": "best",
                "url": "https://example.com/a",
                "content": "snippet",
                "publishedDate": "2026-11-01",
            },
            {"title": "unsafe", "url": "javascript:bad()"},
        ],
    }

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["X-Forwarded-For"] == "127.0.0.1"
        engine = request.url.params["engines"]
        return httpx.Response(
            200,
            json={
                "results": [{**r, "engines": [engine]} for r in lists.get(engine, [])],
                "unresponsive_engines": [["c", "timeout"]] if engine == "c" else [],
            },
        )

    engine = FakeEngine({"https://example.com/a": page("https://example.com/a")})
    client = SearxngClient(
        SearchSettings(cjk_engines="a,b,c"), engine=engine, transport=httpx.MockTransport(transport)
    )
    try:
        result = await client.search("异步", SearchOptions(site="example.com", scrape_top=1))
        assert len(result.results) == 1
        # Engine a was requested first, so its title stands; b's longer snippet and date fill in.
        assert result.results[0].title == "low"
        assert result.results[0].snippet == "snippet"
        assert result.results[0].published == "2026-11-01"
        assert result.results[0].engines == ("a", "b")
        assert result.results[0].document is not None
        assert [(e.name, e.ok) for e in result.engines] == [("a", True), ("b", True), ("c", False)]
        assert sorted(r.url.params["engines"] for r in seen) == ["a", "b", "c"]
        assert {r.url.params["q"] for r in seen} == {"site:example.com 异步"}
        assert {r.url.params["pageno"] for r in seen} == {"1"}
        await client.search("かな", SearchOptions(engines="explicit"))
        assert seen[-1].url.params["engines"] == "explicit"
    finally:
        await client.close()


async def test_site_searches_drop_results_from_other_hosts() -> None:
    # Bing ignores site: and returns off-site pages; the filter must not depend on engines.
    urls = [
        "https://other.org/kubernetes",
        "https://docs.example.com/guide",
        "https://notexample.com/page",
        "https://example.com/start",
    ]

    def backend(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"url": url, "score": 1} for url in urls]})

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        result = await client.search("q", SearchOptions(engines="bing", site="example.com"))
        assert sorted(r.url for r in result.results) == [
            "https://docs.example.com/guide",
            "https://example.com/start",
        ]
    finally:
        await client.close()


async def test_empty_results_preserve_failed_engine_health() -> None:
    def backend(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "unresponsive_engines": [["b", "blocked"]]})

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        result = await client.search("q", SearchOptions(engines="a,b"))
        assert result.degraded and not result.results
        assert [(engine.name, engine.ok) for engine in result.engines] == [
            ("a", True),
            ("b", False),
        ]
    finally:
        await client.close()


async def test_connection_failure_is_a_value() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = SearxngClient(transport=httpx.MockTransport(broken))
    try:
        result = await client.search("q", SearchOptions(engines="a"))
        assert not result.results
        warning = " ".join(result.warnings)
        assert "start Docker Desktop or Docker Engine and run hearth setup" in warning
        assert "SearXNG, start that server" in warning
    finally:
        await client.close()


def test_cjk_queries_use_the_default_engines_unless_a_cjk_set_is_configured() -> None:
    default = SearchOptions()
    assert routed_options("分布式锁", default, "").engines is None
    assert routed_options("分布式锁", default, "quark,360search").engines == "quark,360search"
    assert routed_options("redis lock", default, "quark,360search").engines is None


@pytest.mark.parametrize("fallback", [None, False, True])
async def test_scrape_top_reads_pass_the_paid_fallback_choice(fallback: bool | None) -> None:
    asked: list[ScrapeOptions | None] = []

    class Recording(FakeEngine):
        async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
            asked.append(options)
            return await super().scrape(url, options)

    def transport(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        return httpx.Response(
            200,
            json={"results": [{"title": "a", "url": "https://example.com/a", "engines": [engine]}]},
        )

    engine = Recording({"https://example.com/a": page("https://example.com/a")})
    client = SearxngClient(
        SearchSettings(), engine=engine, transport=httpx.MockTransport(transport)
    )
    try:
        await client.search("q", SearchOptions(engines="a", scrape_top=1, fallback=fallback))
    finally:
        await client.close()
    assert len(asked) == 1 and asked[0] is not None and asked[0].fallback is fallback
