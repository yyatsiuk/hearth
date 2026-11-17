import httpx

from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search import SearxngClient
from hearth.search.parsing import SearchPayload, normalize_results, routed_options
from tests.support.fake_engine import FakeEngine, page


async def test_routing_dedup_health_and_scrape_top() -> None:
    seen: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["X-Forwarded-For"] == "127.0.0.1"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "low",
                        "url": "https://EXAMPLE.com/a?utm_source=x",
                        "score": 1,
                        "engines": ["a"],
                    },
                    {
                        "title": "best",
                        "url": "https://example.com/a",
                        "score": 5,
                        "content": "snippet",
                        "engines": ["b"],
                        "publishedDate": "2026-11-01",
                    },
                    {"title": "unsafe", "url": "javascript:bad()"},
                ],
                "unresponsive_engines": [["c", "timeout"]],
            },
        )

    engine = FakeEngine({"https://example.com/a": page("https://example.com/a")})
    client = SearxngClient(
        SearchSettings(cjk_engines="a,b,c"), engine=engine, transport=httpx.MockTransport(transport)
    )
    try:
        result = await client.search("异步", SearchOptions(site="example.com", scrape_top=1))
        assert len(result.results) == 1 and result.results[0].title == "best"
        assert result.results[0].engines == ("a", "b")
        assert result.results[0].document is not None
        assert [(e.name, e.ok) for e in result.engines] == [("a", True), ("b", True), ("c", False)]
        assert seen[0].url.params["q"] == "site:example.com 异步"
        assert seen[0].url.params["engines"] == "a,b,c"
        assert seen[0].url.params["pageno"] == "1"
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
        assert "docker compose up -d" in " ".join(result.warnings)
    finally:
        await client.close()


def test_cjk_queries_use_the_default_engines_unless_a_cjk_set_is_configured() -> None:
    default = SearchOptions()
    assert routed_options("分布式锁", default, "").engines is None
    assert routed_options("分布式锁", default, "quark,360search").engines == "quark,360search"
    assert routed_options("redis lock", default, "quark,360search").engines is None


def test_engine_crawl_age_is_not_part_of_a_snippet() -> None:
    # DuckDuckGo opened a 2023 paper's snippet with "4 days ago ·": when the engine last
    # saw the page, which reads as the page's date and goes stale in the search cache.
    payload = SearchPayload.model_validate(
        {
            "results": [
                {"url": "https://example.org/a", "content": "4 days ago · In total, the set"},
                {"url": "https://example.org/b", "content": "1 hour ago - Breaking news text"},
                {"url": "https://example.org/c", "content": "Sep 1, 2023 · A dated abstract"},
                {"url": "https://example.org/d", "content": "3 days ago we shipped a release"},
            ]
        }
    )

    snippets = {r.url: r.snippet for r in normalize_results(payload, limit=10)}

    assert snippets == {
        "https://example.org/a": "In total, the set",
        "https://example.org/b": "Breaking news text",
        # An absolute date is the engine's claim about the page; it is passed on as given.
        "https://example.org/c": "Sep 1, 2023 · A dated abstract",
        # Without the separator the words are the page's own sentence.
        "https://example.org/d": "3 days ago we shipped a release",
    }
