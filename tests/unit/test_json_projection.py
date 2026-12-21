"""A question naming fields reads those fields across every record before any other field."""

import json
import re
from typing import Any

import pytest
from mcp.types import CallToolResult

from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.output.document import render_document
from hearth.tools.requests import ScrapeRequest
from tests.support.reply_service import installed_replies
from tests.unit.test_json_records import _doc, _rows, _works

URL = "https://api.example.test/data"
QUERY = "title cited_by_count"
NEXT = re.compile(r"^Next records: scrape (\{.*\})$", re.M)


def _tuples(reply: str) -> list[tuple[int, str, int]]:
    # Other fields may follow the two named ones when every record still fits.
    line = re.compile(r"\[(\d+)\] title: (.+?) · cited_by_count: (\d+)(?: · .*)?")
    found = [line.fullmatch(r) for r in _rows(reply)]
    assert all(found), _rows(reply)[:3]
    return [(int(m[1]), m[2], int(m[3])) for m in found if m]


def _expected(count: int) -> list[tuple[int, str, int]]:
    return [(i, f"Paper {i}", 900 - i) for i in range(count)]


def _slim(count: int) -> dict[str, Any]:
    """Records with a few optional fields, small enough for one line each."""
    return {
        "results": [
            {"id": f"W{i}", "title": f"Paper {i}", "cited_by_count": 5000 - i, "year": 2023}
            for i in range(count)
        ]
    }


async def _mcp(monkeypatch: pytest.MonkeyPatch, value: object, **args: Any) -> str:
    async def scrape(request: ScrapeRequest) -> Document:
        return _doc(value).model_copy(update={"url": request.url})

    installed_replies(monkeypatch, scrape=scrape)
    result = await mcp_server.server.call_tool("scrape", {"url": URL, "fallback": False, **args})
    assert isinstance(result, CallToolResult) and not result.is_error
    return "\n".join(item.text for item in result.content if item.type == "text")


def test_the_named_fields_cover_every_record_before_the_other_fields() -> None:
    reply = render_document(_doc(_works(200)), query=QUERY)
    assert _tuples(reply) == _expected(200)
    assert "$.results: 200 of 200 records shown." in reply and "4,112 (meta.count)" in reply
    assert len(reply) < 12_000
    left = next(line for line in reply.splitlines() if line.startswith("Fields left out"))
    assert "id" in left and "doi" in left


def test_other_fields_stay_while_every_record_still_fits() -> None:
    reply = render_document(_doc(_works(12)), query=QUERY)
    assert len(_rows(reply)) == 12
    assert all("id: https://example.test/W" in row and "doi:" in row for row in _rows(reply))


def test_a_record_id_stays_when_the_named_fields_cannot_tell_records_apart() -> None:
    twins = [{"id": f"W{i}", "title": f"Paper {i // 2}", "cited_by_count": 5} for i in range(400)]
    reply = render_document(_doc({"results": twins}), query=QUERY)
    assert len(_rows(reply)) == 400
    assert all(f" · id: W{i}" in row for i, row in enumerate(_rows(reply)))


def test_the_note_on_time_units_survives_the_projection() -> None:
    quakes = [
        {"id": f"q{i}", "title": f"Quake {i}", "time": 1_795_709_892_510 + i} for i in range(300)
    ]
    reply = render_document(_doc({"features": quakes}), query="title time")
    assert len(_rows(reply)) == 300
    assert "time: 2026-11-26T16:18:12Z" in _rows(reply)[0]
    assert "Times in UTC (to the second), from epoch milliseconds: time." in reply


async def test_a_projection_continues_from_its_offset_with_the_same_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = _slim(1500)
    seen: list[tuple[int, str, int]] = []
    args: dict[str, Any] = {"query": QUERY}
    pages = 0
    while pages < 10:
        reply = await _mcp(monkeypatch, value, **args)
        pages += 1
        rows = _tuples(reply)
        assert rows and len(reply) <= 30_000
        assert [r[0] for r in rows] == list(range(len(seen), len(seen) + len(rows)))
        seen += rows
        if not (step := NEXT.search(reply)):
            break
        args = json.loads(step[1])
        assert args["query"] == QUERY and args["offset"] == len(seen)
        args.pop("url")
    assert seen == [(i, f"Paper {i}", 5000 - i) for i in range(1500)] and 1 < pages <= 3


def test_an_offset_pages_a_ranked_first_page_in_order() -> None:
    records = [
        {"id": f"R{i}", "name": f"Record number {i} with a long name " * 3} for i in range(12)
    ]
    records[7]["grade"] = "B"
    records[9]["grade"] = "C"
    first = render_document(_doc(records), 900, query="grade")
    assert "[7] grade: B" in first and "Omit query" in first
    later = render_document(_doc(records), 900, query="grade", offset=4)
    positions = [int(row[1 : row.index("]")]) for row in _rows(later)]
    assert positions == list(range(4, 4 + len(positions))) and positions[0] == 4
    assert f"records 4-{3 + len(positions)} of 12 shown" in later


def test_a_ranked_page_says_which_records_it_did_not_weigh() -> None:
    records = [{"id": f"R{i}", "name": f"Record {i}"} for i in range(2100)]
    records[7]["grade"] = "B"
    records[2050]["grade"] = "C"
    reply = render_document(_doc(records), 2500, query="grade")
    assert "[7] grade: B" in reply and "[2050]" not in reply
    assert "records 0-1,999 of 2,100" in reply and "offset=2000" in reply


def test_a_requested_price_keeps_the_currency_it_is_in() -> None:
    records = [
        {
            "id": f"P{i}",
            "title": f"Product {i} " + "x" * 40,
            "price": 100 + i,
            "currency": "EUR" if i % 2 else "USD",
            "region": "EU",
            "description": "d" * 80,
        }
        for i in range(400)
    ]
    shown = _rows(render_document(_doc(records), query="title price"))
    assert len(shown) > 200
    assert all(re.search(r"price: \d+ · currency: (EUR|USD)", row) for row in shown)


def test_a_requested_figure_keeps_a_currency_that_sits_above_it() -> None:
    records = [
        {
            "title": f"Tank {i} " + "x" * 40,
            "price": {"amount": 5 + i},
            "currency": "EUR" if i % 2 else "USD",
            "notes": "n" * 120,
        }
        for i in range(400)
    ]
    shown = _rows(render_document(_doc(records), query="title price"))
    assert len(shown) > 200 and all(re.search(r"currency: (EUR|USD)", row) for row in shown)
