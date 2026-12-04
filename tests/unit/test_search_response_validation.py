import httpx

from hearth.models import SearchOptions
from hearth.search.client import SearxngClient


async def test_malformed_search_entries_preserve_valid_results_and_health() -> None:
    payload = {
        "results": [
            {"url": "https://example.com/a", "title": None, "content": None},
            {"url": "https://example.com/b", "title": "good", "engines": ["a"]},
            {"url": ["invalid"], "title": "bad"},
            {"url": "https://example.com/c", "score": {"bad": "type"}},
            None,
        ],
        "unresponsive_engines": [["b", "timeout"]],
    }
    client = SearxngClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    )
    try:
        result = await client.search("q", SearchOptions(engines="a,b"))
        assert [r.url for r in result.results] == ["https://example.com/a", "https://example.com/b"]
        assert result.results[0].title == result.results[0].snippet == ""
        assert [(e.name, e.ok) for e in result.engines] == [("a", True), ("b", False)]
        assert not any("docker compose" in warning for warning in result.warnings)
    finally:
        await client.close()


async def test_invalid_backend_response_does_not_claim_connection_failure() -> None:
    client = SearxngClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[])))
    try:
        response = await client.search("q", SearchOptions(engines="a"))
        assert response.warnings and "invalid" in response.warnings[0].lower()
        assert "docker compose" not in response.warnings[0]
    finally:
        await client.close()
