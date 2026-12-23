"""Structured reads preserve source paths, record boundaries and raw access."""

import json
from datetime import UTC, datetime

import pytest
from mcp.types import CallToolResult

from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.direct.client import RawResource
from hearth.mcp import server as mcp_server
from hearth.models import Document, ScrapeOptions, SearchResponse, SearchResult
from hearth.output.document import render_document, render_header
from hearth.reading.focus import focused
from hearth.search.output import render_search
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies


def _body(text: str) -> str:
    """The reply without its delimiter lines; their random token can hold any short digit run."""
    return "\n".join(line for line in text.splitlines() if "token=" not in line)


def test_exact_path_preserves_hyphenated_keys_and_record_boundaries() -> None:
    source = json.dumps(
        {"results": {"app-worker": [{"requests": 314, "seconds": 12}]}, "app-worker": 99}
    )
    doc = page("https://example.com/data.json", text=source).model_copy(
        update={"content_type": "json"}
    )
    text = render_document(doc, 400, query='$.results["app-worker"][0]')
    assert '$.results["app-worker"][0] {"requests":314,"seconds":12}' in text
    assert "99" not in _body(text)
    missing = render_document(doc, 400, query='$.results["app"][0]')
    assert "Path not found." in missing
    assert "Matching fields" not in missing


@pytest.mark.parametrize(
    ("query", "shown"),
    [
        ("$.harbour['Boats at anchor']", '$.harbour["Boats at anchor"] 27001'),
        ("$['harbour'].quay", "$.harbour.quay 80002"),
        (r"$.harbour['Pilot\'s log']", '$.harbour["Pilot\'s log"] 31003'),
        ("$.harbour['The \"Tern\"']", r'$.harbour["The \"Tern\""] 45004'),
    ],
)
def test_a_path_may_quote_its_keys_with_single_quotes(query: str, shown: str) -> None:
    # Five digits: a shorter number can also be the minute in the time the reply shows.
    harbour = {
        "Boats at anchor": 27001,
        "quay": 80002,
        "Pilot's log": 31003,
        'The "Tern"': 45004,
    }
    doc = page("https://example.com/data.json", text=json.dumps({"harbour": harbour})).model_copy(
        update={"content_type": "json"}
    )
    text = _body(render_document(doc, 400, query=query))
    assert shown in text
    others = {str(value) for value in harbour.values()} - {shown.rsplit(" ", 1)[1]}
    assert not any(f" {other}" in text or f":{other}" in text for other in others)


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
    assert "1 of 3 items" in text and "1 of 2 items" in text and "save(url, path=" in text
    assert not any(value in _body(text) for value in ("101", "303", "404", "alpine"))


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


def test_a_large_record_list_pages_by_record() -> None:
    source = json.dumps({"total": 200, "items": [{"name": f"record-{i}"} for i in range(200)]})
    doc = page("https://example.com/data.json", text=source).model_copy(
        update={"content_type": "json"}
    )
    summary = render_document(doc, 500)
    assert "of 200 records shown. The source reports 200 (total) in all." in summary
    assert "[0] name: record-0" in summary and "record-199" not in summary
    following = int(summary.split("Next records: offset=")[1].split(";")[0])
    paged = render_document(doc, 500, offset=following)
    assert f"[{following}] name: record-{following}" in paged
    assert f"[{following - 1}] " not in paged


def test_json_preview_shows_small_values_when_a_single_field_exceeds_the_budget() -> None:
    source = json.dumps(
        {"labels": ["blue"], "description": "long " * 500, "latest": {"count": 37, "open": False}}
    )
    doc = page("https://api.example.test/records", text=source).model_copy(
        update={"content_type": "json"}
    )
    reply = render_document(doc, 180)
    assert "latest.count: 37" in reply and "latest.open: false" in reply
    assert "long " * 50 not in reply and "Left out to fit: description." in reply
    assert "offset=0" in reply


@pytest.mark.parametrize("budget", [30_000, 600])
def test_no_query_shows_values_from_few_wide_records(budget: int) -> None:
    records = [
        {
            **{f"field_{i}": "" for i in range(15)},
            "description": "x" * 1000,
            "issued": f"2026-01-0{row}",
            "reason": f"Schedule change {row}",
        }
        for row in (1, 2, 3)
    ]
    source = json.dumps({"meta": {"count": 3}, "entries": records})
    doc = page("https://api.example.test/entries", text=source).model_copy(
        update={"content_type": "json"}
    )
    reply = render_document(doc, budget)
    for row in (1, 2, 3):
        assert f"[{row - 1}] " in reply and f"issued: 2026-01-0{row}" in reply
        assert f"reason: Schedule change {row}" in reply
    assert "Empty in every record: field_0, field_1" in reply and len(reply) < 3000


@pytest.mark.parametrize(("count", "detail_chars"), [(200, 0), (3, 3000)])
def test_every_record_of_a_list_shows_within_the_default_budget(
    count: int, detail_chars: int
) -> None:
    source = json.dumps(
        [{"code": f"value-{i}", "detail": "x" * detail_chars} for i in range(count)]
    )
    doc = page("https://api.example.test/list", text=source).model_copy(
        update={"content_type": "json"}
    )
    reply = render_document(doc)
    assert f"$: {count} of {count} records shown." in reply
    assert f"[{count - 1}] code: value-{count - 1}" in reply and len(reply) < 30_000
    if detail_chars:
        assert "x" * 161 not in reply and "Text over 160 characters is cut (…)." in reply
    else:
        assert "Empty in every record: detail." in reply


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
    async def scrape(request: ScrapeRequest) -> Document:
        return page(
            request.url,
            text='{"rows":[{"label":"2.1.11-lts","quantity":30},'
            '{"label":"2.1.12-lts","quantity":60}]}',
        ).model_copy(update={"content_type": "json"})

    installed_replies(monkeypatch, scrape=scrape)
    result = await mcp_server.server.call_tool(
        "scrape", {"url": "https://example.com/data.json", "query": "quantity for 2.1.12-lts"}
    )
    assert isinstance(result, CallToolResult) and not result.is_error
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert '$.rows[1] {"label":"2.1.12-lts","quantity":60}' in text
    assert '"label":"2.1.11-lts"' not in text


def _json_read(value: object, query: str, limit: int = 4000) -> str:
    doc = page("https://example.com/catalog.json", text=json.dumps(value)).model_copy(
        update={"content_type": "json"}
    )
    return render_document(doc, limit, query=query)


@pytest.mark.parametrize("selector", ["17.12-stable", '"17.12-stable"', "`17.12-stable`"])
def test_complete_identifier_beats_fragments_in_other_records(selector: str) -> None:
    records = [
        {
            "name": "17.11-stable",
            "last_updated": "2026-11-12",
            "images": [
                {"architecture": "arm64", "size": 101},
            ],
        },
        {
            "name": "17.12-stable",
            "last_updated": "2026-11-13",
            "images": [
                {"architecture": "arm64", "size": 202},
            ],
        },
    ]
    text = _json_read({"items": records}, f"{selector} arm64 size")
    assert "$.items[1]" in text and '"size":202' in text
    assert "17.11-stable" not in text and '"size":101' not in text


def test_named_parent_survives_when_another_parent_matches_child_filters() -> None:
    records = [
        {"code": "AB-900", "items": [{"os": "linux", "architecture": "arm64", "size": 101}]},
        {"code": "AB-901", "items": [{"os": "linux", "architecture": "amd64", "size": 202}]},
    ]
    text = _json_read(records, "AB-901 linux arm64 size")
    assert '"code":"AB-901"' in text and '"code":"AB-900"' not in text
    assert '"size":101' not in text


def test_direct_identifier_beats_a_nested_reference_to_that_record() -> None:
    text = _json_read(
        [
            {"id": "release-101", "size": 101, "related": [{"id": "release-202"}]},
            {"id": "release-202", "size": 202},
        ],
        'size for "release-202"',
    )
    assert '$[1] {"id":"release-202","size":202}' in text
    assert "$[0]" not in text


def test_unknown_complete_identifier_does_not_substitute_a_similar_record() -> None:
    text = _json_read([{"name": "2.1.9-edge", "size": 101}], "2.1.8-edge size")
    assert "No matching fields or records." in text


def test_unquoted_numeric_name_is_not_a_newest_count() -> None:
    records = [
        {"name": "17.2-stable", "updated_at": "2026-11-10", "last_viewed": "2026-11-23"},
        {"name": "17.3-stable", "updated_at": "2026-11-20", "last_viewed": "2026-11-21"},
        {"name": "18.2-stable", "updated_at": "2026-11-22", "last_viewed": "2026-11-23"},
    ]
    text = _json_read(records, "newest 17 stable version date")
    assert "Date filter on updated_at: newest 1." in text
    assert '"name":"17.3-stable"' in text and '"name":"18.2-stable"' not in text
    assert "Date filter on updated_at: newest 2." in _json_read(records, "newest 2 names")


def test_feed_metadata_version_does_not_turn_a_count_into_a_name() -> None:
    xml = (
        '<feed version="2.0">'
        "<entry><name>First</name><published>2026-11-20</published></entry>"
        "<entry><name>Second</name><published>2026-11-23</published></entry>"
        "</feed>"
    )
    doc = page("https://example.com/feed.xml", text=xml).model_copy(update={"content_type": "xml"})
    text = render_document(doc, query="latest 2 entry names by published")
    assert "Date filter on published: newest 2." in text
    assert text.index('"First"') < text.index('"Second"')


def test_latest_date_comes_from_the_rows_not_a_sibling_metadata_object() -> None:
    text = _json_read(
        [
            {"last_updated": "2026-11-23"},
            [
                {"id": "A100", "date": "2025", "size": 202},
                {"id": "B100", "date": "2024", "size": 101},
            ],
        ],
        "latest 2 ids and dates",
    )
    assert "$[1]: 2 of 2 items. Date filter on date: newest 2." in text
    assert "A100" in text and "B100" in text


def test_latest_does_not_consume_a_dated_identifier_or_use_it_as_a_clock() -> None:
    records = [
        {"name": "2026-11-05", "updated_at": "2026-11-22"},
        {"name": "2026-11-06", "updated_at": "2026-11-20"},
    ]
    text = _json_read(records, "latest 2026-11-05 date")
    assert "Date filter on updated_at: newest 1." in text
    assert '"name":"2026-11-05"' in text and '"name":"2026-11-06"' not in text


def test_recency_uses_record_dates_unless_activity_field_is_named() -> None:
    records = [
        {"name": "front", "item_last_pulled": "2026-11-23", "updated_at": "2026-11-12"},
        {"name": "back", "item_last_pulled": "2026-11-18", "updated_at": "2026-11-15"},
    ]
    default = _json_read({"items": records}, "newest item name and date")
    assert "Date filter on updated_at: newest 1." in default and '"name":"back"' in default
    explicit = _json_read({"items": records}, "newest by item_last_pulled")
    assert "Date filter on item_last_pulled: newest 1." in explicit and '"name":"front"' in explicit


def test_tied_records_keep_source_order_and_report_the_omitted_matches() -> None:
    docs = [{"name": f"catalog-{i}-stable"} for i in range(25)]
    text = _json_read(docs, "stable")
    assert "$: 20 of 25 items. 25 matched." in text
    assert text.index("catalog-0-stable") < text.index("catalog-19-stable")
    assert "catalog-20-stable" not in text
    tight = _json_read(docs, "stable", 120)
    assert "25 matched." in tight and "catalog-0-stable" in tight


def test_bare_field_prefers_its_value_to_related_records() -> None:
    result = _json_read(
        {"aliases": ["A-19"], "related": [{"name": "aliases", "value": 400}]}, "aliases"
    )
    assert '$.aliases ["A-19"]' in result and '"value":400' not in result


def test_direct_json_record_summary_can_answer_an_uncurated_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/record.json"
    raw = RawResource(
        url,
        url,
        200,
        {"content-type": "application/json"},
        b'{"aliases":["A-19"],"inactive":false}',
        datetime.now(UTC),
    )
    capture = AdapterCapture("record", url, (raw,))
    summary = page(url, text="Record outline: aliases, inactive")
    monkeypatch.setattr(AdapterCapture, "_summary", lambda self, options: summary)
    for query, expected in (("aliases", '$.aliases ["A-19"]'), ("inactive", "$.inactive false")):
        with focused(query, 200):
            doc = capture.parse(ScrapeOptions())
        assert expected in render_document(doc, 200, query=query)
    assert "A-19" not in render_document(capture.parse(ScrapeOptions()))


def test_oversized_named_string_shows_a_labelled_prefix_within_budget() -> None:
    result = _json_read({"details": "a" * 9000}, "details", 60)
    assert "Requested value (partial)." in result
    value = next(line for line in result.splitlines() if line.startswith("$.details "))
    assert value.endswith('"…') and "aaaa" in value and len(value) <= 60
    generous = _json_read({"details": "a" * 9000}, "details", 30_000)
    assert "Requested value (partial)." in generous
    assert (
        len(next(line for line in generous.splitlines() if line.startswith("$.details "))) <= 2400
    )


def test_four_small_records_with_tags_show_every_record_without_a_query() -> None:
    records = [{"detail": "word " * 130, "tags": [1, 2, 3, 4]} for _ in range(4)]
    source = json.dumps({"records": records})
    doc = page("https://api.example.test/entries", text=source).model_copy(
        update={"content_type": "json"}
    )
    reply = render_document(doc)
    assert "$.records: 4 of 4 records shown." in reply
    assert reply.count("tags: 1, 2, 3 and 1 more") == 4


def _campaigns(count: int, remedy: str) -> list[dict[str, object]]:
    return [
        {
            "NHTSACampaignNumber": f"2{i}V00{i}000",
            "parkIt": False,
            "parkOutSide": i % 2 == 0,
            "Component": "ELECTRICAL SYSTEM",
            "Remedy": remedy,
        }
        for i in range(count)
    ]


_REMEDY = "Dealers will replace the battery modules, free of charge. " * 18


def test_a_named_field_survives_a_stop_word_in_its_name() -> None:
    # "it" is a stop word; naming parkOutSide as well used to drop parkIt from every record.
    text = _json_read({"results": _campaigns(3, "Replace it.")}, "parkOutSide parkIt")
    assert text.count("parkIt: false · parkOutSide: ") == 3


def test_long_text_is_cut_at_a_sentence_and_every_record_keeps_its_short_fields() -> None:
    records = {"results": _campaigns(8, _REMEDY)}
    roomy = _json_read(records, "Remedy parkOutSide", 30_000)
    # Over 900 characters: shortened at a sentence end, not dropped as a left-out field.
    assert roomy.count("free of charge. […] · parkOutSide: ") == 8
    assert "left out" not in roomy
    tight = _json_read(records, "Remedy parkOutSide", 3_000)
    assert "$.results: 8 of 8 records shown." in tight
    assert tight.count("free of charge. […] · parkOutSide: ") == 8


@pytest.mark.parametrize("count", [3, 25])
def test_adapter_record_answers_named_fields_for_every_record(
    monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    url = "https://example.com/recalls.json"
    body = json.dumps({"Count": count, "results": _campaigns(count, "Replace it.")})
    raw = RawResource(
        url, url, 200, {"content-type": "application/json"}, body.encode(), datetime.now(UTC)
    )
    capture = AdapterCapture("record", url, (raw,))
    summary = page(url, text="A written summary of the campaigns, without their flags.")
    monkeypatch.setattr(AdapterCapture, "_summary", lambda self, options: summary)
    query = "parkOutSide parkIt"
    with focused(query, 3000):
        reply = render_document(capture.parse(ScrapeOptions()), 3000, query=query)
    shown = min(count, 20)
    assert reply.count('"parkIt":false') == shown and reply.count('"parkOutSide":') == shown
    if count > 20:
        assert "$.results: 20 of 25 items. 25 matched." in reply
        assert "Query a left-out record by its path, such as $.results[20]." in reply


def test_record_lines_name_the_fields_they_leave_out() -> None:
    source = json.dumps({"results": _campaigns(4, _REMEDY)})
    doc = page("https://api.example.test/recalls", text=source).model_copy(
        update={"content_type": "json"}
    )
    reply = render_document(doc, 1200)
    assert reply.count("parkOutSide: ") == 4 and "Remedy: " not in reply
    assert "Fields left out to fit: Remedy." in reply


_PLACES = [
    {"name": "Texas", "state": "Texas", "pop": 31500000},
    {"name": "Austin city", "state": "Texas", "pop": 1002632},
    {"name": "Dallas city", "state": "Texas", "pop": 1310000},
    {"name": "San Jose city", "state": "California", "pop": 989814},
]


def test_each_key_a_question_names_returns_its_records() -> None:
    # The name with more words used to win alone, as in a CSV of Census places.
    text = _json_read(_PLACES, "Austin city, San Jose city population")
    assert '"name":"Austin city"' in text and '"name":"San Jose city"' in text
    assert "Dallas" not in _body(text)
    missing = _json_read(_PLACES, "Austin city, Fresno city population")
    assert '"name":"Austin city"' in missing and "No record names: Fresno." in missing
