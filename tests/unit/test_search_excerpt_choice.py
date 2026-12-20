"""Which row and which excerpt a search shows for an address that engines list differently."""

import httpx

from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient

HOST = "https://example.org"


async def search(query: str, rows: dict[str, list[dict[str, str]]], engines: str) -> SearchResponse:
    def backend(request: httpx.Request) -> httpx.Response:
        engine = request.url.params["engines"]
        return httpx.Response(
            200, json={"results": [row | {"engines": [engine]} for row in rows[engine]]}
        )

    client = SearxngClient(transport=httpx.MockTransport(backend))
    try:
        return await client.search(query, SearchOptions(engines=engines, fallback=False))
    finally:
        await client.close()


async def test_an_engine_that_lists_three_years_of_one_report_returns_three_results() -> None:
    def row(query: str, year: int, tonnes: int) -> dict[str, str]:
        return {
            "url": f"{HOST}/report.txt{query}",
            "title": "Regional harvest",
            "content": f"The {year} regional harvest was {tonnes} tonnes.",
        }

    rows = [row("?year=2024", 2024, 200), row("", 2025, 900), row("?year=2023", 2023, 100)]
    reply = await search("regional harvest", {"a": rows}, "a")

    assert [(r.url, r.snippet) for r in reply.results] == [
        (f"{HOST}/report.txt?year=2024", "The 2024 regional harvest was 200 tonnes."),
        (f"{HOST}/report.txt", "The 2025 regional harvest was 900 tonnes."),
        (f"{HOST}/report.txt?year=2023", "The 2023 regional harvest was 100 tonnes."),
    ]


async def test_a_longer_excerpt_does_not_hide_the_only_listing_with_the_quoted_phrase() -> None:
    page = {"url": f"{HOST}/item", "title": "Cobalt transport"}
    rows = {
        "one": [page | {"content": "The cobalt express runs nightly."}],
        "two": [
            page
            | {"content": "The cobalt shuttle is usually delayed by heavy traffic on the highway."}
        ],
    }
    reply = await search('"cobalt express"', rows, "one,two")

    assert [r.snippet for r in reply.results] == ["The cobalt express runs nightly."]
    assert not any("quoted phrase" in warning for warning in reply.warnings)
    assert reply.results[0].engines == ("one", "two")
