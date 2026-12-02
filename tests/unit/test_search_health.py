"""Search warnings and the daemon's recorded status describe the pages the caller gets."""

import logging
from unittest.mock import Mock

import pytest
from starlette.requests import Request

from hearth.caller import replying
from hearth.daemon.reads import Reads
from hearth.daemon.schemas import SearchRequest
from hearth.models import SearchOptions
from hearth.search_output import render_search
from tests.unit.test_search_topic import _mock_client

QUERY = "inspect battery capacity"
GUIDE = {"title": "Battery capacity guide", "url": "https://manual.example/guide"}
METER = {"title": "Battery meter", "url": "https://meter.example/battery"}
RUSSIAN = "замена аккумулятора ноутбука"
RU_GUIDE = {"title": "Замена аккумулятора", "url": "https://guide.example/battery"}
RU_METER = {"title": "Аккумуляторы для ноутбука", "url": "https://meter.example/battery"}


@pytest.mark.parametrize(
    ("query", "rows", "failed", "requested", "returned", "status"),
    [
        pytest.param(QUERY, {"a": [GUIDE], "b": [GUIDE]}, {}, 2, 1, "degraded", id="same-page"),
        pytest.param(
            QUERY,
            {
                "a": [GUIDE],
                "b": [{"title": "Battery manual", "url": GUIDE["url"] + "?ref=another.test"}],
            },
            {},
            2,
            2,
            "degraded",
            id="referral-alias",
        ),
        pytest.param(
            QUERY,
            {
                "a": [GUIDE],
                "b": [{"title": "Battery manual", "url": "https://manual.example:8000/guide"}],
            },
            {},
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
            "degraded",
            id="no-topical-contributor",
        ),
        pytest.param(QUERY, {"a": [GUIDE], "b": [GUIDE]}, {}, 1, 1, "ok", id="two-contributors"),
        pytest.param(QUERY, {"a": [GUIDE, METER], "b": []}, {}, 2, 2, "degraded", id="one-source"),
        pytest.param(QUERY, {"a": [GUIDE], "b": [METER]}, {}, 1, 1, "degraded", id="below-cut"),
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
    reads = Reads(Mock(search=client), logging.getLogger(__name__))
    options = SearchOptions(engines=",".join(rows), max_results=requested)
    request = Request({"type": "http"})
    try:
        response = await reads.search(SearchRequest(cwd="/", query=query, options=options), request)
    finally:
        await client.close()

    assert len(response.results) == returned
    for surface in ("cli", "mcp"):
        with replying(surface, "search"):
            first_line = render_search(response).splitlines()[0]
        assert first_line.startswith("WARNING:") == (status != "ok"), first_line
    assert request.state.log_fields["status"] == status
