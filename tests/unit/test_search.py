import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import Document, ScrapeOptions, SearchOptions
from hearth.search.client import SearxngClient
from hearth.search.health import degraded
from hearth.search.health import status as search_status
from hearth.search.output import render_search
from hearth.search.parsing import PLAIN_WORDS_ENGINE, routed_options
from tests.support.fake_engine import FakeEngine, page


async def test_routing_dedup_health_and_scrape_top() -> None:
    seen: list[httpx.Request] = []
    lists = {
        "a": [{"title": "low 异步", "url": "https://EXAMPLE.com/a?utm_source=x"}],
        "b": [
            {
                "title": "best 异步",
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
        SearchSettings(cjk_engines="a,b,c", min_interval_s=0),
        engine=engine,
        transport=httpx.MockTransport(transport),
    )
    try:
        result = await client.search("异步", SearchOptions(site="example.com", scrape_top=1))
        assert len(result.results) == 1
        # Engine a was requested first, so its title stands; b's longer snippet fills in.
        assert result.results[0].title == "low 异步"
        assert result.results[0].snippet == "snippet"
        assert result.results[0].published is None
        assert result.results[0].engines == ("a", "b")
        assert result.results[0].document is not None
        assert [(e.name, e.ok) for e in result.engines] == [("a", True), ("b", True), ("c", False)]
        assert sorted(r.url.params["engines"] for r in seen) == ["a", "a", "b", "b", "c", "c"]
        assert {r.url.params["q"] for r in seen} == {"site:example.com 异步", "异步"}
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
        "https://example.com.other.org/page",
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
        assert result.warnings == ("3 results from other sites were dropped for site:example.com.",)
    finally:
        await client.close()


async def test_inline_site_query_filters_off_site_merges_www_and_notes_short_list() -> None:
    lists = {
        PLAIN_WORDS_ENGINE: [
            {
                "title": "PDF Budget 2024 - Canada",
                "url": "https://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf",
            },
            {
                "title": "National Bank summary",
                "url": "https://www.nbc.ca/budget-2024.pdf",
            },
            {
                "title": "Look-alike host",
                "url": "https://budget.canada.ca.example.org/2024/budget-2024.pdf",
            },
        ],
        "yandex": [
            {
                "title": "Budget 2024",
                "url": "https://budget.canada.ca/2024/report-rapport/budget-2024.pdf",
            },
            {
                "title": "Subdomain archive",
                "url": "https://archive.budget.canada.ca/2024/toc.html",
            },
        ],
    }

    def backend(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        rows = [{**row, "engines": [engine]} for row in lists.get(engine, [])]
        return httpx.Response(200, json={"results": rows})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    query = "Canada Budget 2024 full report pdf site:budget.canada.ca"
    try:
        short = await client.search(
            query, SearchOptions(engines=f"{PLAIN_WORDS_ENGINE},yandex", max_results=5)
        )
        full = await client.search(
            query, SearchOptions(engines=f"{PLAIN_WORDS_ENGINE},yandex", max_results=2)
        )
    finally:
        await client.close()

    assert [r.url for r in short.results] == [
        "https://www.budget.canada.ca/2024/report-rapport/budget-2024.pdf",
        "https://archive.budget.canada.ca/2024/toc.html",
    ]
    assert short.results[0].engines == (PLAIN_WORDS_ENGINE, "yandex")
    assert short.warnings == ("2 results from other sites were dropped for site:budget.canada.ca.",)
    rendered = render_search(short)
    assert "Warning: 2 results from other sites were dropped for site:budget.canada.ca." in rendered
    assert "nbc.ca" not in rendered and "budget.canada.ca.example.org" not in rendered
    # When enough on-site results remain to fill max_results, no drop line is added.
    assert len(full.results) == 2 and not full.warnings


async def test_empty_results_preserve_failed_engine_health() -> None:
    def backend(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "unresponsive_engines": [["b", "blocked"]]})

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        result = await client.search("q", SearchOptions(engines="a,b"))
        assert degraded(result) and not result.results
        assert search_status(result) == "empty"
        assert [(engine.name, engine.ok) for engine in result.engines] == [
            ("a", True),
            ("b", False),
        ]
    finally:
        await client.close()


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError, httpx.ReadTimeout, httpx.RemoteProtocolError]
)
async def test_connection_failure_is_a_value(failure: type[httpx.TransportError]) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise failure("backend did not answer", request=request)

    client = SearxngClient(transport=httpx.MockTransport(broken))
    try:
        result = await client.search("q", SearchOptions(engines="a"))
        assert not result.results
        assert search_status(result) == "error"
        assert "Status: ERROR" in render_search(result)
        assert "Zero results." not in render_search(result)
        warning = " ".join(result.warnings)
        assert "start Docker Desktop or Docker Engine and run hearth setup" in warning
        assert "SearXNG, start that server" in warning
    finally:
        await client.close()


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(500, text="boom"), httpx.Response(200, text="<html>not json</html>")],
)
async def test_a_backend_that_answers_no_request_is_an_error(answer: httpx.Response) -> None:
    client = SearxngClient(transport=httpx.MockTransport(lambda request: answer))
    try:
        result = await client.search("q", SearchOptions(engines="a,b"))
        assert search_status(result) == "error"
        rendered = render_search(result)
        assert rendered.startswith("Status: ERROR\nSearch backend returned an invalid or failed")
        assert "Zero results." not in rendered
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
