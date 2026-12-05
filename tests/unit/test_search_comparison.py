import asyncio
from datetime import UTC, datetime

import httpx

from hearth.config import SearchSettings
from hearth.models import SearchOptions
from hearth.search.client import SearxngClient
from hearth.search.comparison import comparison_queries
from hearth.search.health import degraded
from tests.support.fake_engine import FakeEngine, page


async def test_explicit_comparison_keeps_each_rows_first_source_and_search_restrictions() -> None:
    question = "Compare the capacities of Red, Green and Blue using the annual report."
    asked: list[str] = []

    def backend(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            return httpx.Response(200, json={"engines": []})
        params = request.url.params
        assert params["language"] == "en" and params["time_range"] == "year"
        query = params["q"]
        asked.append(query)
        color = next((word for word in ("Red", "Green", "Blue") if word in query), "")
        hits = [
            {"url": f"https://example.org/{color}/{i}", "title": color, "content": query}
            for i in range(3)
        ]
        return httpx.Response(200, json={"results": hits})

    today = datetime.now(UTC).date().isoformat()
    urls = [
        f"https://example.org/{color}/{i}" for color in ("Red", "Green", "Blue") for i in range(3)
    ]
    engine = FakeEngine({url: page(url, text="Published: " + today) for url in urls})
    client = SearxngClient(
        SearchSettings(min_interval_s=0), engine=engine, transport=httpx.MockTransport(backend)
    )
    try:
        response = await client.search(
            question,
            SearchOptions(
                engines="one",
                site="example.org",
                lang="en",
                time_range="year",
                max_results=3,
            ),
        )
    finally:
        await client.close()
    rows = comparison_queries(question)
    assert sorted(asked) == sorted([*rows, *(f"site:example.org {q}" for q in rows)])
    assert [r.url for r in response.results] == [
        f"https://example.org/{c}/0" for c in ("Red", "Green", "Blue")
    ]


def test_row_queries_share_the_unit_and_leave_ambiguous_questions_whole() -> None:
    assert comparison_queries("Compare the ages of North, South, and West in years.") == (
        "the ages of North in years",
        "the ages of South in years",
        "the ages of West in years",
    )
    assert not comparison_queries("Compare the North, which closed in 1999, and the West.")
    assert not comparison_queries("Compare the ages of North and South.")
    assert not comparison_queries("Compare the costs of 1,000, 2,000 and 3,000 units.")


async def test_comparison_rows_are_searched_together_within_the_shared_slots() -> None:
    in_flight = peak = 0

    async def backend(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.05)
        in_flight -= 1
        query = request.url.params["q"]
        return httpx.Response(200, json={"results": [{"url": f"https://example.org/{query}"}]})

    client = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    try:
        response = await client.search(
            "Compare the heights of Red, Green and Blue.", SearchOptions(engines="one")
        )
    finally:
        await client.close()
    assert len(response.results) == 3
    # Two rows run at once (the client's two query slots); one after another would peak at 1.
    assert peak == 2


async def test_comparison_credits_topical_engines_per_row_and_reports_final_shortfalls() -> None:
    question = "Compare prices of apples, pears, and oranges"

    async def compare(
        *, corroborated: bool, failed_engine: str | None = None, limit: int = 3
    ) -> tuple[bool, tuple[str, ...]]:
        def backend(request: httpx.Request) -> httpx.Response:
            params = request.url.params
            fruit = params["q"].split()[-1]
            rows = [{"title": fruit, "url": f"https://example.org/{fruit}"}]
            if params["engines"] == "b" and not corroborated:
                rows = (
                    [{**rows[0], "title": "Roses", "url": "https://example.org/1"}]
                    if fruit == "apples"
                    else []
                )
            if params["engines"] == "c":
                rows = [{"title": "Roses", "url": "https://garden.example/roses"}]
            if params["engines"] == "a" and fruit == "apples":
                rows[0]["url"] = "https://example.org/1"
            # A timeout for one fruit still leaves part of this comparison unanswered.
            failures = (
                [[failed_engine, "timeout"]]
                if params["engines"] == failed_engine and fruit == "oranges"
                else []
            )
            if params["engines"] == "d" or failures:
                rows = []
            return httpx.Response(200, json={"results": rows, "unresponsive_engines": failures})

        client = SearxngClient(
            SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend)
        )
        try:
            response = await client.search(
                question, SearchOptions(engines="a,b,c,d", max_results=limit)
            )
            assert len(response.results) == limit
            if failed_engine == "a":
                assert [r.engines for r in response.results] == [("a",), ("a",)]
            return degraded(response), response.warnings
        finally:
            await client.close()

    assert await compare(corroborated=False) == (False, ())
    assert await compare(corroborated=False, failed_engine="d") == (True, ())
    assert await compare(corroborated=True, failed_engine="d") == (False, ())
    # The only topical source filled both requested slots despite missing one fruit.
    assert await compare(corroborated=False, failed_engine="a", limit=2) == (False, ())


def test_comparison_leaves_a_quoted_comma_in_the_original_query() -> None:
    assert not comparison_queries("Compare prices of «tea, coffee», and juice")
    assert not comparison_queries("Compare prices of 「tea」, milk and juice")
    assert len(comparison_queries("Compare today’s prices of tea, milk and juice")) == 3  # noqa: RUF001
