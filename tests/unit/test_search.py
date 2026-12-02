import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import Document, ScrapeOptions, SearchOptions
from hearth.search import SearxngClient
from hearth.search.parsing import PLAIN_WORDS_ENGINE, plain_arabic_listing, routed_options
from hearth.search_output import render_search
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
        SearchSettings(cjk_engines="a,b,c"), engine=engine, transport=httpx.MockTransport(transport)
    )
    try:
        result = await client.search("异步", SearchOptions(site="example.com", scrape_top=1))
        assert len(result.results) == 1
        # Engine a was requested first, so its title stands; b's longer snippet and date fill in.
        assert result.results[0].title == "low 异步"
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


@pytest.mark.parametrize(
    "answer", ["page", "empty", "foreign", "blocked", "invalid", "off-topic", "short"]
)
async def test_arabic_listing_uses_other_enabled_engines_when_needed(answer: str) -> None:
    engines = ["duckduckgo web", "yandex", "yahoo", "naver"]
    asked = []

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(
                200,
                json={"engines": [{"name": name, "categories": ["general"]} for name in engines]},
            )
        name = request.url.params["engines"]
        asked.append(name)
        state = answer if name == "yandex" else "page"
        rows = [{"url": "https://example.org/cloud", "engines": [name], "title": "الغيوم"}]
        if state == "foreign":
            rows[0]["engines"] = ["another-engine"]
        elif state == "invalid":
            rows[0]["url"] = "javascript:bad()"
        elif state == "off-topic":
            rows[0].update(url="https://example.org/shoes", title="shoes")
        return httpx.Response(
            200,
            json={
                "results": [] if state in {"empty", "blocked"} else rows,
                "unresponsive_engines": [[name, "CAPTCHA"]] if state == "blocked" else [],
            },
        )

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        options = SearchOptions(max_results=2 if answer == "short" else 1)
        result = await client.search("كيف تتشكل الغيوم", options, on_answer=lambda _: None)
    finally:
        await client.close()
    assert asked[0] == "yandex"
    assert sorted(asked) == (["yandex"] if answer == "page" else sorted(engines))
    assert [r.url for r in result.results] == ["https://example.org/cloud"]
    assert [e.name for e in result.engines] == (["yandex"] if answer == "page" else engines)
    assert next(e.ok for e in result.engines if e.name == "yandex") == (
        answer not in {"off-topic", "blocked"}
    )


def test_arabic_script_route_is_limited_to_plain_unscoped_queries() -> None:
    query = "كيف تتشكل الغيوم"
    assert plain_arabic_listing(query, SearchOptions())
    for other in ("१२३", "١٢٣", "what does غيم mean", "雲のしくみ", "дорога", "cloud"):
        assert not plain_arabic_listing(other, SearchOptions())
    for options in (
        SearchOptions(engines="yahoo"),
        SearchOptions(categories="news"),
        SearchOptions(site="example.org"),
        SearchOptions(lang="ar"),
        SearchOptions(deep=True),
        SearchOptions(max_results=11),
    ):
        assert not plain_arabic_listing(query, options)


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
