"""Search warnings and the daemon's recorded status describe the pages the caller gets."""

import json
import logging
import re
from unittest.mock import Mock

import httpx
import pytest
from starlette.requests import Request

from hearth.config import SearchSettings
from hearth.daemon.scrape_call import Reads
from hearth.models import SearchOptions, SearchResponse
from hearth.search.client import SearxngClient
from hearth.search.output import render_search, render_search_json
from hearth.tools.caller import replying
from hearth.tools.requests import SearchRequest
from tests.unit.test_search_stragglers import STALLED, TimedBackend
from tests.unit.test_search_topic import _mock_client

QUERY = "inspect battery capacity"
GUIDE = {"title": "Battery capacity guide", "url": "https://manual.example/guide"}
METER = {"title": "Battery capacity meter", "url": "https://meter.example/battery"}
RUSSIAN = "замена аккумулятора ноутбука"
RU_GUIDE = {"title": "Замена аккумулятора", "url": "https://guide.example/battery"}
RU_METER = {"title": "Аккумуляторы для ноутбука", "url": "https://meter.example/battery"}


@pytest.mark.parametrize(
    ("query", "rows", "failed", "requested", "returned", "status"),
    [
        pytest.param(QUERY, {"a": [GUIDE], "b": [GUIDE]}, {}, 2, 1, "ok", id="same-page"),
        pytest.param(
            QUERY,
            {
                "a": [GUIDE],
                "b": [
                    {"title": "Battery capacity manual", "url": GUIDE["url"] + "?ref=another.test"}
                ],
                "yandex": [],
            },
            {"yandex": "timeout"},
            2,
            2,
            "degraded",
            id="referral-alias",
        ),
        pytest.param(
            QUERY,
            {
                "a": [GUIDE],
                "b": [
                    {"title": "Battery capacity manual", "url": "https://manual.example:8000/guide"}
                ],
                "yandex": [],
            },
            {"yandex": "timeout"},
            2,
            2,
            "ok",
            id="distinct-port",
        ),
        pytest.param(
            QUERY,
            {
                "a": [{"title": "Roses", "url": "https://roses.example/book"}],
                "b": [{"title": "Tides", "url": "https://ocean.example/map"}],
            },
            {},
            2,
            2,
            "ok",
            id="no-topical-contributor",
        ),
        pytest.param(QUERY, {"a": [GUIDE], "b": [GUIDE]}, {}, 1, 1, "ok", id="two-contributors"),
        pytest.param(QUERY, {"a": [GUIDE, METER], "b": []}, {}, 2, 2, "ok", id="one-source"),
        pytest.param(QUERY, {"a": [GUIDE], "b": [METER]}, {}, 1, 1, "ok", id="below-cut"),
        pytest.param(
            QUERY,
            {"a": [GUIDE, METER], "yandex": []},
            {"yandex": "timeout"},
            2,
            2,
            "degraded",
            id="single-contributor-after-timeout",
        ),
        pytest.param(
            QUERY,
            {"a": [GUIDE], "b": [METER], "yandex": []},
            {"yandex": "suspended"},
            3,
            2,
            "degraded",
            id="short-after-suspension",
        ),
        pytest.param(QUERY, {"a": [], "b": []}, {}, 2, 0, "empty", id="no-pages"),
        pytest.param(
            QUERY,
            {"a": [GUIDE], "b": [METER], "c": [], "d": []},
            {"c": "timeout", "d": "suspended"},
            2,
            2,
            "ok",
            id="two-failures-full-answer",
        ),
        pytest.param(
            RUSSIAN,
            {"a": [RU_GUIDE], "b": [RU_METER], "yandex": []},
            {"yandex": "timeout"},
            2,
            2,
            "degraded",
            id="script-engine-failed",
        ),
        pytest.param(
            RUSSIAN,
            {"a": [RU_GUIDE], "b": [RU_METER], "yandex": []},
            {},
            2,
            2,
            "ok",
            id="script-engine-answered-empty",
        ),
    ],
)
async def test_recorded_status_and_warning_on_returned_pages(
    query: str,
    rows: dict[str, list[dict[str, str]]],
    failed: dict[str, str],
    requested: int,
    returned: int,
    status: str,
) -> None:
    client = _mock_client(rows, unresponsive=failed)
    options = SearchOptions(engines=",".join(rows), max_results=requested)
    response, first_line = await _check_report(client, query, options, status)
    assert len(response.results) == returned
    if query == RUSSIAN and status == "degraded":
        assert first_line == (
            "WARNING: search is degraded; "
            "all requested engines with measured coverage for this script failed (yandex)."
        )
    elif status == "degraded":
        assert "yandex" in first_line.lower()
        reason = "timed out" if failed["yandex"] == "timeout" else "suspend"
        assert reason in first_line.lower()


async def _check_report(
    client: SearxngClient, query: str, options: SearchOptions, status: str
) -> tuple[SearchResponse, str]:
    reads = Reads(Mock(search=client), logging.getLogger(__name__))
    request = Request({"type": "http"})
    try:
        response = await reads.search(SearchRequest(cwd="/", query=query, options=options), request)
    finally:
        await client.close()

    warnings = json.loads(render_search_json(response))["warnings"]
    json_headlines = [w for w in warnings if w.startswith("WARNING:")]
    for surface in ("cli", "mcp"):
        with replying(surface, "search"):
            first_line = render_search(response).splitlines()[0]
        assert first_line.startswith("WARNING:") == (status != "ok"), first_line
        assert json_headlines == ([first_line] if status != "ok" else [])
    assert request.state.log_fields["status"] == status
    return response, first_line


async def test_one_contributor_fills_request_after_hearth_stops_waiting() -> None:
    backend = TimedBackend({"one": 0, "junk": 0, "naver": STALLED}, off_topic=frozenset({"junk"}))
    client = SearxngClient(
        SearchSettings(min_interval_s=0, straggler_wait_s=0.05),
        transport=httpx.MockTransport(backend),
    )
    response, headline = await _check_report(
        client, QUERY, SearchOptions(engines="one,junk,naver", max_results=1), "degraded"
    )
    assert [r.engines for r in response.results] == [("one",)]
    wait = re.search(r"hearth stopped waiting for naver after (\d+(?:\.\d+)? s)", headline, re.I)
    assert wait and wait[1] in render_search(response).splitlines()[-1]
    assert backend.abandoned == ["naver"]


async def test_complete_quoted_phrase_counts_as_evidence_in_engine_health() -> None:
    client = _mock_client(
        {
            "a": [{"title": "Meta Ads", "url": "https://a.example/guide"}],
            "b": [{"title": "Budget for Meta Ads", "url": "https://b.example/guide"}],
            "c": [],
        },
        unresponsive={"c": "timeout"},
    )
    try:
        result = await client.search(
            '"Meta Ads" budget', SearchOptions(engines="a,b,c", max_results=2)
        )
    finally:
        await client.close()
    assert not render_search(result).startswith("WARNING:")
