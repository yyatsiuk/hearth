"""A JSON reply shows the records as rows, an object as fields by path, and says when empty."""

import json
from datetime import UTC, datetime
from pathlib import Path

from hearth.answers.data.json_cells import cells
from hearth.answers.data.json_records import NoRecords, Records, find_records
from hearth.answers.data.reply import EMPTY
from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.models import Document
from hearth.output.document import render_document
from hearth.output.render import save_document
from hearth.structured.tree import parse
from tests.support.fake_engine import page


def _doc(value: object) -> Document:
    return page("https://api.example.test/data", text=json.dumps(value)).model_copy(
        update={"content_type": "json"}
    )


def _tree(value: object) -> object:
    parsed = parse(json.dumps(value), "json")
    assert parsed is not None
    return parsed[0]


def _rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("[")]


def _works(count: int) -> dict[str, object]:
    return {
        "meta": {"count": 4112, "page": 1, "per_page": count},
        "results": [
            {
                "id": f"https://example.test/W{i}",
                "title": f"Paper {i}",
                "publication_year": 2023,
                "cited_by_count": 900 - i,
                "primary_location": {
                    "landing_page_url": f"https://example.test/landing/{i}",
                    "source": {"id": f"https://example.test/S{i}", "display_name": "Venue X"},
                },
                "authorships": [
                    {"author_position": "middle", "author": {"display_name": f"Author {i}-{j}"}}
                    for j in range(7)
                ],
                "doi": f"https://doi.org/10.5555/{i}",
            }
            for i in range(count)
        ],
        "group_by": [],
    }


def test_the_main_list_is_found_at_any_path_but_not_inside_a_record() -> None:
    feature = {"type": "Feature", "properties": {"name": "Cafe"}, "geometry": {"type": "Point"}}
    found = find_records(_tree({"type": "FeatureCollection", "features": [feature] * 3}))
    assert isinstance(found, Records) and found.path == ("features",)
    items = [{"DOI": f"10.5555/{i}", "title": [f"Work {i}"]} for i in range(2)]
    found = find_records(_tree({"status": "ok", "message": {"total-results": 9, "items": items}}))
    assert isinstance(found, Records) and found.path == ("message", "items")
    found = find_records(_tree([{"page": 1, "total": 2}, [{"id": "A"}, {"id": "B"}]]))
    assert isinstance(found, Records) and found.path == (1,)
    # A work with many fields and a long reference list is one record, not an envelope.
    work = {f"field_{i}": i for i in range(20)}
    work["reference"] = [{"key": f"r{i}", "unstructured": "x" * 200} for i in range(30)]
    assert find_records(_tree({"status": "ok", "message": work})) is None
    paper = {"title": "One paper", "authors": [{"name": f"Author {i}"} for i in range(40)]}
    assert find_records(_tree(paper)) is None
    # A records name allows a wider envelope: Algolia answers with 13 fields beside its hits.
    search = {"hits": [{"title": f"Story {i}"} for i in range(5)]} | {f"m{i}": i for i in range(12)}
    found = find_records(_tree(search))
    assert isinstance(found, Records) and found.path == ("hits",)


def test_records_under_a_records_name_are_found_beside_heavy_metadata() -> None:
    # OpenAlex's long API-key notice outweighed two small author records in a batch read.
    value = {
        "meta": {"notice": "No API key, so this request shares a budget. " * 12, "count": 3},
        "results": [
            {"display_name": "Yoshua Bengio", "cited_by_count": 900},
            {"display_name": "Y. Bengio", "cited_by_count": 50},
        ],
        "group_by": [],
    }
    reply = render_document(_doc(value), 8000)
    assert "$.results: 2 of 2 records shown." in reply
    assert "[1] display_name: Y. Bengio · cited_by_count: 50" in reply


def test_an_empty_list_is_found_where_records_belong() -> None:
    empty = _tree({"results": [], "resultSetSize": 0, "warnings": []})
    assert find_records(empty) == NoRecords(("results",))
    assert find_records(_tree([])) == NoRecords(())
    assert find_records(_tree({"tags": [], "name": "x"})) is None


def test_cells_flatten_objects_and_name_lists() -> None:
    record = _tree(
        {
            "primary_location": {"source": {"display_name": "Nature"}},
            "content": {"title": {"value": "A title"}},
            "keywords": ["a", "b", "c", "d"],
            "author": [{"given": "Ziwei", "family": "Ji"}, {"given": "Nayeon", "family": "Lee"}],
            "authorships": [{"author": {"display_name": f"Name {i}"}} for i in range(7)],
            "notes": None,
        }
    )
    found = {cell.label: cell for cell in cells(record)}
    assert found["primary_location.source.display_name"].text == "Nature"
    assert found["content.title.value"].text == "A title"
    assert found["keywords"].text == "a, b, c and 1 more"
    assert found["author"].text == "Ziwei Ji, Nayeon Lee"
    assert found["authorships"].text == "Name 0, Name 1, Name 2 and 4 more"
    assert found["notes"].empty


def test_a_record_list_is_one_line_per_record_with_the_source_counts() -> None:
    reply = render_document(_doc(_works(5)))
    assert "$.results: 5 of 5 records shown." in reply
    assert "The source reports 4,112 (meta.count) in all. Paging: meta.page 1" in reply
    rows = _rows(reply)
    assert [row.split(" · ")[0] for row in rows] == [f"[{i}] title: Paper {i}" for i in range(5)]
    for i, row in enumerate(rows):
        assert f"cited_by_count: {900 - i}" in row and "publication_year: 2023" in row
        assert "primary_location.source.display_name: Venue X" in row
        assert f"authorships: Author {i}-0, Author {i}-1, Author {i}-2 and 4 more" in row
    assert len(reply) < 3000


def test_the_budget_keeps_fields_most_records_have_and_names_the_rest() -> None:
    records = [
        {"code": f"C{i}", "city": "Springfield", "rare": "only here" if i == 0 else None}
        | {f"extra_{k}": f"value {k} of a longer field" for k in range(8)}
        | {"note": ""}
        for i in range(4)
    ]
    reply = render_document(_doc({"rows": records}), 1200)
    assert len(_rows(reply)) == 4 and all("code: C" in row for row in _rows(reply))
    assert not any("rare:" in row for row in _rows(reply))
    left = next(line for line in reply.splitlines() if line.startswith("Fields left out"))
    assert "rare" in left and "Empty in every record: note." in reply


def test_offset_pages_through_the_records() -> None:
    doc = _doc([{"id": f"item-{i}", "detail": "word " * 30} for i in range(500)])
    first = render_document(doc, 3000)
    shown = len(_rows(first))
    assert 0 < shown < 500 and f"Next records: offset={shown};" in first
    second = render_document(doc, 3000, offset=shown)
    assert _rows(second)[0].startswith(f"[{shown}] id: item-{shown}")
    assert f"$: records {shown:,}-" in second
    assert "is past the last record" in render_document(doc, 3000, offset=900)


def test_a_question_leads_each_row_with_the_fields_it_names() -> None:
    inspections = [
        {
            "dba": "CORNER DELI",
            "boro": "Brooklyn",
            "inspection_date": f"2026-11-2{i}T00:00:00.000",
            "violation_description": "Food was held at the wrong temperature. " * 30,
            "grade": "A",
            "grade_date": f"2026-11-2{i}T00:00:00.000",
            "record_date": "2026-11-25T06:00:17.000",
        }
        for i in range(3)
    ]
    reply = render_document(_doc(inspections), query="grade inspection date")
    for row in _rows(reply):
        assert row.split(" · ")[:3] == [
            row.split(" · ")[0].split("] ")[0] + "] grade: A",
            row.split(" · ")[1],
            row.split(" · ")[2],
        ]
        assert " · grade_date: " in row and row.index("inspection_date") < row.index("dba")
    asked = render_document(_doc(inspections), query="violation description")
    # A field the question names is not cut at the usual 160 characters.
    assert all("temperature. […]" in row and len(row) > 300 for row in _rows(asked))


def test_epoch_times_and_compact_dates_read_as_iso_in_time_named_fields() -> None:
    quakes = [
        {
            "id": 1795157356340 + i,
            "properties": {
                "title": f"M 4.{i} - Somewhere",
                "time": 1795157356340 + i,
                "updated": 1795727628000,
                "count": 1795157356,
                "price": 1234567890,
            },
            "created_at": 1795157356,
            "report_date": "20261019",
            "termination_date": "20261399",
            "elapsed_time": 1234,
            "modified": 99999999999999,
        }
        for i in range(3)
    ]
    reply = render_document(_doc({"features": quakes}))
    row = _rows(reply)[0]
    assert "properties.time: 2026-11-20T06:49:16Z" in row
    assert "properties.updated: 2026-11-26T21:13:48Z" in row
    assert "created_at: 2026-11-20T06:49:16Z" in row and "report_date: 2026-10-19" in row
    # Not a time: an id, a count, a price, an impossible date, a short or too long number.
    assert "id: 1795157356340" in row and "properties.count: 1795157356" in row
    assert "properties.price: 1234567890" in row and "termination_date: 20261399" in row
    assert "elapsed_time: 1234" in row and "modified: 99999999999999" in row
    head = next(line for line in reply.splitlines() if line.startswith("$.features:"))
    assert "from epoch milliseconds: properties.time, properties.updated." in head
    assert "Times in UTC (to the second)" in head
    assert "Times in UTC, from epoch seconds: created_at." in head
    assert "Dates from YYYYMMDD: report_date." in head
    assert reply.count("epoch milliseconds") == 1


def test_rows_lead_with_the_fields_that_describe_a_record() -> None:
    recalls = [
        {
            "city": "Davie",
            "state": "FL",
            "event_id": f"7527{i}",
            "status": "Terminated",
            "product_description": f"Vitamin gummies, lot {i}. " * 8,
            "classification": "Class II",
            "reason_for_recall": "Undeclared allergen. " * 5,
            "recall_number": f"F-027{i}-2017",
        }
        for i in range(3)
    ]
    for row in _rows(render_document(_doc({"results": recalls}))):
        labels = [pair.split(": ")[0] for pair in row.split("] ", 1)[1].split(" · ")]
        assert labels[:4] == [
            "status",
            "product_description",
            "classification",
            "reason_for_recall",
        ]
        assert labels[4:7] == ["city", "state", "event_id"]
    # A list whose first field already names the record keeps its order.
    titled = [
        {"title": f"T{i}", "city": "Davie", "description": "Long text. " * 20} for i in range(3)
    ]
    for row in _rows(render_document(_doc(titled))):
        assert row.index("city:") < row.index("description:")
    # The label of one coded attribute is not the record's description: source order stays.
    coded = [
        {"camis": f"5006{i}", "dba": "A DELI", "cuisine_description": "American", "score": i}
        for i in range(3)
    ]
    for row in _rows(render_document(_doc(coded))):
        assert row.split("] ", 1)[1].startswith("camis:")


def test_with_little_room_matching_records_come_first_with_their_positions() -> None:
    records = [
        {"id": f"R{i}", "name": f"Record number {i} with a long name " * 3} for i in range(12)
    ]
    records[7]["grade"] = "B"
    records[9]["grade"] = "C"
    reply = render_document(_doc(records), 900, query="grade")
    rows = _rows(reply)
    assert any(row.startswith("[7] grade: B · name: Record number 7") for row in rows)
    assert any(row.startswith("[9] grade: C · name: Record number 9") for row in rows)
    assert len(rows) < 12 and "of 12 records shown" in reply


def test_an_empty_list_is_said_in_words_and_stays_a_successful_read() -> None:
    reply = render_document(_doc({"results": [], "resultSetSize": 0, "warnings": []}))
    assert "Status: ok" in reply
    assert EMPTY.replace("empty list:", "empty list ($.results):") in reply
    assert "The source reports 0 (resultSetSize) in all." in reply


def test_one_large_object_shows_its_fields_by_path_and_the_asked_ones_first() -> None:
    work = {
        "title": ["A study of folding"],
        "container-title": ["Nature"],
        "is-referenced-by-count": 19048,
        "issued": {"date-parts": [[2024, 5, 8]]},
        "author": [{"given": f"Given{i}", "family": f"Family{i}"} for i in range(48)],
        "license": [{"URL": "https://creativecommons.org/licenses/by/4.0", "delay": 0}],
        "abstract": "Long abstract text. " * 200,
        "indexed": {"timestamp": 1795709892510},
        **{f"field-{i}": f"value {i}" for i in range(20)},
    }
    doc = _doc({"status": "ok", "message-type": "work", "message": work})
    reply = render_document(doc)
    assert "$.message: 28 fields" in reply and "title: A study of folding" in reply
    assert "author: Given0 Family0, Given1 Family1, Given2 Family2 and 45 more" in reply
    assert "issued.date-parts: [2024,5,8]" in reply and "is-referenced-by-count: 19048" in reply
    assert "indexed.timestamp: 2026-11-26T16:18:12Z" in reply
    assert "Times in UTC (to the second), from epoch milliseconds: indexed.timestamp." in reply
    lone = render_document(_doc({"data": [work], "total": 1}))
    assert (
        "$.data[0]: the only record, 28 fields" in lone and "The source reports 1 (total)" in lone
    )
    assert "offset=0" not in lone
    asked = render_document(doc, query="authors licence").splitlines()
    first = asked.index(next(line for line in asked if line.startswith("$.message:")))
    assert asked[first + 1].startswith("author: Given0 Family0, Given1 Family1")
    assert asked[first + 2] == "license: https://creativecommons.org/licenses/by/4.0"


def test_a_json_answer_saved_to_a_json_path_is_the_body_as_received(tmp_path: Path) -> None:
    body = '{"results":[{"id":1}],"count":1}'
    doc = page("https://api.example.test/data", text=body).model_copy(
        update={"content_type": "json"}
    )
    saved = save_document(doc, tmp_path / "x.json", [tmp_path])
    assert Path(saved).read_text(encoding="utf-8") == body and json.loads(
        Path(saved).read_text(encoding="utf-8")
    )
    markdown = save_document(doc, tmp_path / "x.md", [tmp_path])
    assert Path(markdown).read_text(encoding="utf-8").startswith("---\n")
    reply = render_document(doc.model_copy(update={"saved_path": saved}))
    assert f"Saved: {saved} ({len(body)} bytes, the JSON body as received)" in reply


def test_minified_json_counts_the_words_of_its_keys_and_values() -> None:
    body = json.dumps({"items": [{"title": "Accurate structure prediction", "n": 1}]})
    raw = RawResource(
        "https://api.example.test/w",
        "https://api.example.test/w",
        200,
        {"content-type": "application/json"},
        body.replace(" ", "").encode(),
        datetime.now(UTC),
    )
    document = from_raw(raw)
    assert document is not None and document.stats.words == 5


def test_fields_that_locate_a_record_outrank_bookkeeping_dates() -> None:
    # Austin's permits kept the status and expiry dates and left the address out (2026-11-26).
    permits = [
        {
            "permit_type_desc": "Building Permit",
            "permit_class": "R- 101 Single Family Houses",
            "work_class": "New",
            "applieddate": "2026-11-01T00:00:00.000",
            "issue_date": f"2026-11-2{i}T00:00:00.000",
            "day_issued": "TUESDAY",
            "calendar_year_issued": "2026",
            "fiscal_year_issued": "2027",
            "issued_in_last_30_days": "Yes",
            "issue_method": "Permit Center",
            "status_current": "Active",
            "statusdate": "2026-11-25T00:00:00.000",
            "expiresdate": "2027-05-24T00:00:00.000",
            "original_address1": f"{9100 + i} DINGO DR",
            "original_city": "AUSTIN",
            "permit_number": f"2026-15384{i} BP",
        }
        for i in range(5)
    ]
    reply = render_document(_doc(permits))
    for i, row in enumerate(_rows(reply)):
        assert f"original_address1: {9100 + i} DINGO DR" in row and "original_city: AUSTIN" in row
        assert f"permit_number: 2026-15384{i} BP" in row and "issue_date: 2026-11-2" in row
    left = next(line for line in reply.splitlines() if line.startswith("Fields left out"))
    assert "statusdate" in left and "expiresdate" in left


def test_bare_path_selects_value_before_sibling_records_or_empty_list() -> None:
    for files in ([{"label": "unrelated wheel " * 20}] * 40, []):
        doc = _doc({"info": {"requires_dist": ["one", "two"]}, "results": files})
        reply = render_document(doc, 900, query="info.requires_dist")
        assert '$.info.requires_dist ["one","two"]' in reply
        assert "unrelated wheel" not in reply


def test_top_level_keys_take_precedence_over_empty_records_and_dotted_paths() -> None:
    doc = _doc({"results": [], "foo": 123, "literal.key": 456, "literal": {"key": 789}})
    assert "$.foo 123" in render_document(doc, 1000, query="foo")
    assert '$["literal.key"] 456' in render_document(doc, 1000, query="literal.key")
    assert "$.literal.key 789" in render_document(doc, 1000, query="$.literal.key")
