"""A JSON reply claims only what the document says: empty children, totals and other lists."""

import json

import pytest

from hearth.answers.data.json_records import NoRecords, find_records
from hearth.models import Document
from hearth.output.document import render_document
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


def _reply(value: object, limit: int = 4000, **kwargs: object) -> str:
    return render_document(_doc(value), limit, **kwargs)  # type: ignore[arg-type]


def _source_line(reply: str) -> str:
    return next((line for line in reply.splitlines() if "The source reports" in line), "")


# --- An empty child list is not an empty result ---------------------------------------------

_RECORD = {"id": "R-402", "title": "Pump recall", "status": "active", "notes": []}
_PRODUCT = {"product": {"name": "Widget", "price": 99}, "history": {"entries": []}}


@pytest.mark.parametrize(
    ("value", "shown", "empty"),
    [(_RECORD, "Pump recall", "$.notes"), (_PRODUCT, "Widget", "$.history.entries")],
)
def test_a_record_with_an_empty_child_list_is_the_record_not_a_miss(
    value: object, shown: str, empty: str
) -> None:
    assert find_records(_tree(value)) is None
    for query in (None, shown.split(maxsplit=1)[0]):
        reply = _reply(value, query=query)
        assert "No records" not in reply and "no record matched" not in reply
        assert shown in reply


@pytest.mark.parametrize(
    ("value", "empty"), [(_RECORD, "$.notes"), (_PRODUCT, "$.history.entries")]
)
def test_the_empty_child_of_a_record_is_named_as_empty(value: object, empty: str) -> None:
    reply = _reply(value)
    assert f"{empty} is an empty list" in reply


def test_a_large_record_with_an_empty_child_names_it_too() -> None:
    filler = {f"field_{i}": "value " * 20 for i in range(20)}
    record = {"title": "Pump recall", "notes": []} | filler
    reply = _reply(record, 4000)
    assert "No records" not in reply and "$.notes is an empty list" in reply
    assert "title: Pump recall" in reply


@pytest.mark.parametrize(
    "value",
    [
        {"results": [], "resultSetSize": 0, "warnings": []},
        {"results": []},
        {"data": [], "warnings": []},
        {"meta": {"count": 0, "page": 1}, "data": []},
        {"status": "ok", "message": {"total-results": 0, "items": []}},
        {
            "took": 3,
            "timed_out": False,
            "_shards": {"total": 1, "successful": 1},
            "hits": {"total": {"value": 0, "relation": "eq"}, "max_score": None, "hits": []},
        },
        {"responseHeader": {"status": 0, "QTime": 1}, "response": {"numFound": 0, "docs": []}},
        {"total_count": 0, "incomplete_results": False, "items": []},
        {"hits": [], "nbHits": 0, "page": 0, "query": "x", "params": "query=x"},
        {"items": [], "has_more": False, "quota_max": 300, "quota_remaining": 299},
        {"data": [], "links": {"self": "https://example.test/a"}},
        {"found": 0, "hits": [], "out_of": 10, "request_params": {"q": "x"}, "search_time_ms": 1},
        {"success": True, "data": []},
        [],
    ],
)
def test_an_empty_result_list_in_a_result_envelope_still_says_no_records(value: object) -> None:
    assert isinstance(find_records(_tree(value)), NoRecords)
    reply = _reply(value)
    assert "No records." in reply and "no record matched this request" in reply


@pytest.mark.parametrize(
    "value",
    [
        {"title": "Search results", "results": [], "total": 0},
        {"name": "alpha", "items": []},
        {"id": "R-402", "status": "active", "notes": []},
        {"cart_id": "c1", "items": []},
        {"user": {"name": "Ada"}, "items": []},
        {"data": {"user": {"name": "Ada"}, "records": []}},
        {"order": {"price": 5}, "history": {"entries": []}},
    ],
)
def test_an_empty_list_beside_other_content_is_not_a_global_miss(value: object) -> None:
    assert not isinstance(find_records(_tree(value)), NoRecords)
    assert "No records" not in _reply(value)


# --- A total keeps its qualifier -------------------------------------------------------------


def _hits(total: object) -> dict[str, object]:
    return {"hits": {"total": total, "hits": [{"title": "Thing A"}, {"title": "Thing B"}]}}


def test_a_lower_bound_total_is_said_as_at_least() -> None:
    line = _source_line(_reply(_hits({"value": 10000, "relation": "gte"})))
    assert "at least 10,000" in line and "hits.total.value" in line and "relation gte" in line
    assert "The source reports 10,000" not in line


def test_an_exact_total_and_an_unknown_relation_are_stated_literally() -> None:
    exact = _source_line(_reply(_hits({"value": 5, "relation": "eq"})))
    assert "5 (hits.total.value; relation eq) in all" in exact and "at least" not in exact
    other = _source_line(_reply(_hits({"value": 5, "relation": "weird"})))
    assert "relation weird" in other and "5 (hits.total.value" in other
    upper = _source_line(_reply(_hits({"value": 5, "relation": "lte"})))
    assert "at most 5" in upper


@pytest.mark.parametrize(
    ("meta", "word"),
    [
        ({"total": 120, "approximate": True}, "about 120"),
        ({"total": 120, "estimated": "true"}, "about 120"),
        ({"total": 120, "is_estimate": True}, "about 120"),
        ({"total": 120, "accuracy": "estimated"}, "about 120"),
        ({"total": 120, "lower_bound": True}, "at least 120"),
        ({"total": 120, "accuracy": "lower_bound"}, "at least 120"),
        ({"nbHits": 120, "exhaustiveNbHits": False}, "about 120"),
        ({"estimatedTotalHits": 120}, "about 120"),
        ({"approximate_count": 120}, "about 120"),
    ],
)
def test_other_qualifiers_of_a_total_are_carried_into_the_sentence(
    meta: dict[str, object], word: str
) -> None:
    line = _source_line(_reply({"meta": meta, "results": [{"name": "A"}, {"name": "B"}]}))
    assert word in line and "in all" in line


def test_a_qualifier_that_is_false_does_not_weaken_the_total() -> None:
    meta = {"total": 120, "approximate": False, "exact": True}
    line = _source_line(_reply({"meta": meta, "results": [{"name": "A"}, {"name": "B"}]}))
    assert "120 (meta.total" in line and "about" not in line and "at least" not in line


def test_several_counts_are_labelled_by_path_and_none_is_called_the_total() -> None:
    body = {
        "count": 2,
        "total": 57,
        "offset": 0,
        "next": "?offset=2",
        "results": [{"name": "A", "value": 45}, {"name": "B", "value": 30}],
    }
    line = _source_line(_reply(body))
    assert "2 (count" in line and "57 (total" in line and "in all" not in line
    assert "several counts" in line


def test_a_count_equal_to_the_records_shown_with_a_next_page_is_not_called_the_total() -> None:
    body = {
        "data": [{"name": "A"}, {"name": "B"}],
        "meta": {"result_count": 2, "next_token": "abc"},
    }
    line = _source_line(_reply(body))
    assert "2 (meta.result_count" in line and "in all" not in line
    assert "next page" in line


def test_a_lone_count_with_no_next_page_is_still_the_total() -> None:
    line = _source_line(_reply({"meta": {"count": 4112}, "results": [{"name": "A"}]}))
    assert "The source reports 4,112 (meta.count) in all." in line


# --- A second collection is named ---------------------------------------------------------------


def test_a_second_populated_collection_is_named_and_a_small_one_is_shown() -> None:
    body = {
        "results": [{"name": "A", "value": 45}, {"name": "B", "value": 30}],
        "items": [{"name": "C", "value": 55}],
    }
    reply = _reply(body)
    assert "$.results: 2 of 2 records shown." in reply
    assert "$.items: 1 of 1 records shown." in reply and "name: C" in reply


def test_a_second_collection_too_big_to_show_is_named_with_its_length() -> None:
    body = {
        "results": [{"name": f"A{i}", "note": "text " * 20} for i in range(60)],
        "items": [{"name": f"C{i}", "note": "text " * 10} for i in range(40)],
    }
    reply = _reply(body, 1200)
    assert "$.results: " in reply and "of 60 records shown." in reply
    assert "$.items (40 records)" in reply and "name: C39" not in reply


def test_other_arrays_are_named_with_their_kind_and_length() -> None:
    body = {
        "results": [{"name": "A"}, {"name": "B"}],
        "tags": ["x", "y", "z"],
        "group_by": [],
        "meta": {"count": 2, "sources": ["one", "two"]},
    }
    reply = _reply(body)
    assert "$.tags (3 values)" in reply and "$.group_by (empty)" in reply
    assert "$.meta.sources (2 values)" in reply


def test_other_lists_stay_named_on_a_later_page_and_with_a_question() -> None:
    body = {
        "results": [{"name": f"A{i}", "detail": "word " * 30} for i in range(60)],
        "items": [{"name": "C", "detail": "word " * 30} for _ in range(60)],
    }
    later = _reply(body, 1500, offset=10)
    assert "$.items (60 records)" in later
    asked = _reply(body, 1500, query="name detail")
    assert "$.items (60 records)" in asked


def test_a_large_object_beside_the_records_is_named_not_dropped() -> None:
    body = {
        "results": [{"name": "A"}, {"name": "B"}],
        "facets": {f"facet_{i}": i for i in range(30)},
    }
    assert "facets" in _reply(body).split("$.results: 2 of 2 records shown.", 1)[1]


def test_one_large_record_still_names_the_other_list_beside_it() -> None:
    work = {f"field_{i}": f"value {i}" for i in range(40)} | {"abstract": "Long text. " * 200}
    reply = _reply({"data": [work], "total": 1, "items": [{"name": "C"} for _ in range(3)]}, 5000)
    assert "the only record" in reply and "$.items" in reply


def test_a_qualifier_named_after_one_count_belongs_to_that_count_only() -> None:
    body = {
        "count": 2,
        "total": 57,
        "total_relation": "gte",
        "results": [{"name": "A"}, {"name": "B"}],
    }
    line = _source_line(_reply(body))
    assert "at least 57 (total; total_relation gte)" in line
    assert "2 (count; the same as the records shown)" in line


def test_an_odata_answer_keeps_its_count_and_an_empty_value_is_a_result() -> None:
    answer = {
        "@odata.context": "https://example.test/$metadata#Items",
        "@odata.count": 0,
        "value": [],
    }
    assert isinstance(find_records(_tree(answer)), NoRecords)
    reply = _reply({"@odata.count": 12, "value": [{"name": "A"}, {"name": "B"}]})
    assert 'The source reports 12 (["@odata.count"]) in all.' in _source_line(reply)


def test_an_empty_list_beside_the_records_is_named_as_empty() -> None:
    reply = _reply({"results": [{"name": "A"}, {"name": "B"}], "items": []})
    assert "Other lists: $.items (empty)." in reply


def test_of_two_other_lists_the_one_that_fits_is_shown_and_the_other_named() -> None:
    body = {
        "results": [{"name": f"A{i}", "note": "text " * 12} for i in range(8)],
        "small": [{"name": "S0"}],
        "large": [{"name": f"L{i}", "note": "text " * 40} for i in range(50)],
    }
    reply = _reply(body, 2500)
    assert "$.small: 1 of 1 records shown." in reply and "name: S0" in reply
    assert "Other lists: $.large (50 records)." in reply and "name: L49" not in reply


def test_a_page_past_the_last_record_still_names_the_other_lists() -> None:
    body = {
        "results": [{"name": f"A{i}", "note": "text " * 9} for i in range(4)],
        "items": [{"n": 1}],
    }
    reply = _reply(body, 2000, offset=9)
    assert "is past the last record" in reply and "Other lists: $.items (1 record)." in reply
