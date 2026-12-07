import httpx

from hearth.models import SearchOptions
from hearth.search.client import SearxngClient
from hearth.search.forms import EngineOutcome, engine_lists
from hearth.search.parsing import SearchPayload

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


async def test_site_keeps_the_excerpt_that_matched_the_query() -> None:
    url = f"https://{HOST}/docs/ref"

    def backend(req: httpx.Request) -> httpx.Response:
        q = req.url.params["q"]
        engine = req.url.params["engines"]
        snippet = "The navigation menu goes here and contains plenty of unrelated words."
        if engine == "one":
            snippet = "This longer checkpoint overview also covers several unrelated topics."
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


async def test_failed_first_form_does_not_promote_its_engine_in_a_tie() -> None:
    def backend(req: httpx.Request) -> httpx.Response:
        engine = req.url.params["engines"]
        scoped = req.url.params["q"] != QUERY
        if scoped and engine == "one":
            return httpx.Response(503)
        rows = (
            [{"url": f"https://{HOST}/{engine}", "title": QUERY}]
            if scoped == (engine == "two")
            else []
        )
        return httpx.Response(200, json={"results": rows})

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(QUERY, SearchOptions(engines="one,two", site=HOST))
    finally:
        await client.close()
    assert [r.url for r in reply.results] == [f"https://{HOST}/two", f"https://{HOST}/one"]


def test_coverage_counts_failed_and_timed_out_engines_as_empty() -> None:
    outcomes = (
        EngineOutcome("empty", payload=SearchPayload(results=())),
        EngineOutcome("failed", reason="HTTP 503"),
        EngineOutcome("slow", stopped_after_s=1),
    )
    assert [(e.engine, e.results) for e in engine_lists(outcomes, include_failed=True)] == [
        ("empty", ()),
        ("failed", ()),
        ("slow", ()),
    ]


async def test_inline_site_keeps_the_matching_excerpt_before_filtering() -> None:
    url = f"https://{HOST}/manual"
    query = f"{QUERY} site:{HOST}"

    def backend(req: httpx.Request) -> httpx.Response:
        snippet = (
            "A long unrelated introduction and navigation menu for the entire manual."
            if req.url.params["engines"] == "one"
            else "Rebuild a checkpoint."
        )
        return httpx.Response(
            200, json={"results": [{"url": url, "title": "Manual", "content": snippet}]}
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(query, SearchOptions(engines="one,two"))
    finally:
        await client.close()
    assert [(r.url, r.snippet) for r in reply.results] == [(url, "Rebuild a checkpoint.")]


async def test_inline_site_preserves_the_only_quoted_phrase_witness() -> None:
    url = f"https://{HOST}/manual"
    exact = (
        "Restore checkpoint before continuing. This is the complete documented recovery procedure."
    )

    def backend(req: httpx.Request) -> httpx.Response:
        snippet = (
            exact
            if req.url.params["engines"] == "one"
            else "Restore cluster health with checkpoint recovery."
        )
        return httpx.Response(
            200, json={"results": [{"url": url, "title": "Manual", "content": snippet}]}
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        reply = await client.search(
            f'"restore checkpoint" recovery cluster site:{HOST}', SearchOptions(engines="one,two")
        )
    finally:
        await client.close()
    assert reply.results[0].snippet == exact
