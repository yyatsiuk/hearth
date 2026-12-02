import asyncio

import httpx

from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search import SearxngClient

QUERY = "rebuild checkpoint"
HOST = "atlas.example"


async def test_site_combines_both_forms_before_filtering_translations_and_limiting() -> None:
    pages = {
        f"site:{HOST} {QUERY}": ["fr/docs/rebuild", "ja/docs/rebuild", "docs/rebuild"],
        QUERY: ["off-site", "docs/checkpoint"],
    }
    calls: list[str] = []

    def backend(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        assert req.url.params["engines"] == "one"
        assert q not in calls
        calls.append(q)
        rows = [
            {
                "url": f"https://{HOST}/{path}" if path != "off-site" else "https://else.example/a",
                "title": QUERY,
            }
            for path in pages[q]
        ]
        return httpx.Response(200, json={"results": rows})

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(QUERY, SearchOptions(engines="one", site=HOST, max_results=2))
    finally:
        await client.close()
    assert set(calls) == pages.keys()
    assert [r.url for r in reply.results] == [
        f"https://{HOST}/docs/{p}" for p in ("rebuild", "checkpoint")
    ]


async def test_follow_up_only_adds_pages_from_the_resolved_site() -> None:
    query = "Atlas rebuild checkpoint"
    queries: list[str] = []

    def backend(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        queries.append(q)
        rows = [("blog.example", "rebuild"), ("manual.example", "article")]
        if q != query:
            assert q == f"site:{HOST} {query}"
            rows = [("else.example", "tutorial"), (HOST, "docs/checkpoint")]
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": f"https://{host}/{path}",
                        "title": query,
                        "content": f"See https://{HOST}/ref",
                    }
                    for host, path in rows
                ]
            },
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(query, SearchOptions(engines="one"))
    finally:
        await client.close()
    assert queries == [query, f"site:{HOST} {query}"]
    assert {r.url for r in reply.results} == {
        "https://blog.example/rebuild",
        "https://manual.example/article",
        f"https://{HOST}/docs/checkpoint",
    }
    assert any(HOST in note for note in reply.warnings)


async def test_follow_up_keeps_first_answer_when_its_time_runs_out() -> None:
    query = f"https://{HOST} {QUERY}"
    cancelled = asyncio.Event()

    async def backend(req: httpx.Request) -> httpx.Response:
        if req.url.params["q"] != query:
            try:
                await asyncio.Future[None]()
            finally:
                cancelled.set()
        return httpx.Response(200, json={"results": [{"url": "https://blog.example/rebuild"}]})

    client = SearxngClient(SearchSettings(timeout_s=0.08), transport=httpx.MockTransport(backend))
    try:
        async with asyncio.timeout(1):
            reply = await client.search(query, SearchOptions(engines="one"))
    finally:
        await client.close()
    assert reply.degraded
    assert cancelled.is_set() and [r.url for r in reply.results] == ["https://blog.example/rebuild"]
    assert any(HOST in note for note in reply.warnings)


async def test_site_keeps_the_excerpt_that_matched_the_query() -> None:
    url = f"https://{HOST}/docs/ref"

    def backend(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        engine = req.url.params["engines"]
        snippet = "The navigation menu goes here and contains plenty of unrelated words."
        if engine == "two" and q == QUERY:
            snippet = "Rebuild a checkpoint."
        return httpx.Response(
            200, json={"results": [{"url": url, "title": "Manual", "content": snippet}]}
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(QUERY, SearchOptions(engines="one,two", site=HOST))
    finally:
        await client.close()
    assert [(r.url, r.snippet) for r in reply.results] == [(url, "Rebuild a checkpoint.")]
    assert reply.results[0].score == 4.0  # Two engines, irrespective of the number of query forms.


async def test_scoped_query_preserves_ranks_and_leaves_blocked_engine_alone() -> None:
    queries: dict[str, list[str]] = {}
    url = f"https://{HOST}/docs/checkpoint"

    def backend(req: httpx.Request) -> httpx.Response:
        q, engine = (req.url.params[k] for k in ("q", "engines"))
        queries.setdefault(engine, []).append(q)
        if engine == "blocked":
            return httpx.Response(429)
        if q != QUERY:
            return httpx.Response(200, json={"results": []})
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": "https://else.example/entry"},
                    {"url": url},
                ]
            },
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(QUERY, SearchOptions(engines="one,blocked", site=HOST))
    finally:
        await client.close()
    assert queries == {"one": [f"site:{HOST} {QUERY}", QUERY], "blocked": [f"site:{HOST} {QUERY}"]}
    assert [(r.url, r.score) for r in reply.results] == [(url, 0.5)]
    assert [(e.name, e.ok) for e in reply.engines] == [("one", True), ("blocked", False)]


async def test_two_distinct_pages_survive_a_locale_shaped_department_path() -> None:
    rows = [
        {"url": f"https://{HOST}/it/support", "title": "IT support for staff"},
        {"url": f"https://{HOST}/support", "title": "Support for product returns"},
    ]
    client = SearxngClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": rows}))
    )
    try:
        reply = await client.search(
            "support", SearchOptions(engines="one", site=HOST, max_results=2)
        )
    finally:
        await client.close()
    assert [r.url for r in reply.results] == [row["url"] for row in rows]
