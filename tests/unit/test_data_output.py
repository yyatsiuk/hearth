"""Structured reads preserve source paths, record boundaries and raw access."""

import json
from datetime import UTC, datetime

import pytest
from mcp.types import CallToolResult

from hearth import mcp_server
from hearth.daemon.schemas import ScrapeRequest
from hearth.document_output import render_document, render_header
from hearth.models import Document, SearchResponse, SearchResult
from hearth.search_output import render_search
from tests.support.fake_engine import page


def test_latest_pattern_with_nested_record_filter() -> None:
    tags = [
        {
            "name": "17.1-bookworm",
            "last_updated": "2026-11-18",
            "images": [{"architecture": "arm64", "size": 101}],
        },
        {
            "name": "17.4-alpine",
            "last_updated": "2026-11-22",
            "images": [{"architecture": "arm64", "size": 404}],
        },
        {
            "name": "17.3-bookworm",
            "last_updated": "2026-11-20",
            "images": [
                {"architecture": "amd64", "size": 303},
                {"architecture": "arm64", "size": 202},
            ],
        },
    ]
    source = json.dumps({"results": tags})
    doc = page("https://example.com/tags.json", text=source).model_copy(
        update={"content_type": "json"}
    )
    text = render_document(
        doc, 400, query="Newest `17.*-bookworm` name, last_updated and arm64 architecture size"
    )
    assert "$.results[2]" in text and '"last_updated":"2026-11-20"' in text
    assert "$.results[2].images[1]" in text and '"size":202' in text
    assert "1 of 3 items" in text and "1 of 2 items" in text and "save_to" in text
    assert not any(value in text for value in ("101", "303", "404", "alpine"))


def test_xml_date_window_uses_one_field_and_keeps_source_order() -> None:
    xml = """<feed xmlns="urn:news">
    <event><name>First</name><started>2026-11-20T10:00:00Z</started><updated>2026-11-21</updated></event>
    <event><name>Old</name><started>2026-11-10T10:00:00Z</started><updated>2026-11-22</updated></event>
    <event><name>Second</name><started>2026-11-17T10:00:00Z</started><updated>2026-11-17</updated></event>
    </feed>"""
    doc = page("https://example.com/feed.xml", text=xml).model_copy(
        update={"content_type": "xml", "fetched_at": datetime(2026, 11, 23, 12, tzinfo=UTC)}
    )
    text = render_document(doc, 500, query="Event names that started in the last seven days")
    assert "$.feed.event[0]" in text and "$.feed.event[2]" in text
    assert text.index('"First"') < text.index('"Second"')
    assert '"Old"' not in text and "2 of 3 items" in text


def test_large_data_shape_and_explicit_raw_paging() -> None:
    source = json.dumps({"total": 200, "items": [{"name": f"record-{i}"} for i in range(200)]})
    doc = page("https://example.com/data.json", text=source).model_copy(
        update={"content_type": "json"}
    )
    summary = render_document(doc, 500)
    assert '$: keys "total", "items"' in summary
    assert "$.items: 1 of 200 items" in summary and '"record-0"' in summary
    assert "record-1" not in summary and "offset=0" in summary
    raw = render_document(doc, 500, offset=0)
    assert '"record-1"' in raw and "Continue with offset=" in raw


def test_document_header_identifies_cut_fields() -> None:
    doc = page("https://example.com/release", text="The release figure is 45%.").model_copy(
        update={
            "title": "Full statistical release " * 500,
            "meta": {"read_instead": "Copy " * 1000},
        }
    )
    text = render_header(doc)
    assert "Title:" in text and "Read instead:" in text
    assert text.count("(truncated)") == 2
    assert len(text) < 2400
    result = SearchResult(title="Release", url=doc.url, snippet="Description " * 1000)
    listing = render_search(SearchResponse(query="release", results=(result,)))
    assert "Description " in listing and "(truncated)" in listing and len(listing) < 1000


def test_embedded_xml_keeps_every_transaction_with_its_own_values() -> None:
    text = (
        'Metadata\n<XML>\n<?xml version="1.0"?>\n<report>'
        "<transaction><quantity>41</quantity><price>5.50</price></transaction>"
        "<transaction><quantity>52</quantity><price>6.75</price></transaction>"
        "</report>\n</XML>\nEnd"
    )
    doc = page("https://example.com/report.txt", text=text).model_copy(
        update={"content_type": "text"}
    )
    reply = render_document(doc, 300, query="transaction quantity and price")
    assert '$.report.transaction[0] {"quantity":"41","price":"5.50"}' in reply
    assert '$.report.transaction[1] {"quantity":"52","price":"6.75"}' in reply


def test_ambiguous_json_and_xml_entities_keep_the_raw_source() -> None:
    for kind, source in (
        ("json", '{"name":"first","name":"second"}'),
        ("xml", '<!DOCTYPE item [<!ENTITY data "expanded">]><item>&data;</item>'),
    ):
        doc = page("https://example.com/data", text=source).model_copy(
            update={"content_type": kind}
        )
        reply = render_document(doc, 1000, query="item name")
        assert source in reply and "Matching fields and records" not in reply


async def test_mcp_query_selects_fields_from_the_document_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Client:
        async def __aenter__(self) -> "Client":
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def scrape(self, request: ScrapeRequest) -> Document:
            return page(
                request.url,
                text='{"rows":[{"label":"one","quantity":30},{"label":"two","quantity":60}]}',
            ).model_copy(update={"content_type": "json"})

    monkeypatch.setattr(mcp_server, "ServiceClient", Client)
    result = await mcp_server.server.call_tool(
        "scrape", {"url": "https://example.com/data.json", "query": 'quantity for "two"'}
    )
    assert isinstance(result, CallToolResult) and not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert '$.rows[1] {"label":"two","quantity":60}' in text
    assert '"label":"one"' not in text
