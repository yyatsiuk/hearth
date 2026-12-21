"""A question that names one record's title reads that record, wherever it sits in the list."""

import re
from typing import Any

import pytest

from hearth.output.document import render_document
from tests.unit.test_json_records import _doc, _rows

TITLE = "Effects of quiescent cooling in aquaculture"
PAGE = re.compile(r"--- page content \(untrusted; token=[0-9a-f]{32}\) ---\n(.*?)\n--- end", re.S)


def _papers(count: int, at: int, title: str = TITLE) -> dict[str, Any]:
    records = [{"title": f"Paper {i}", "cited_by_count": (i * 33) % 1001} for i in range(count)]
    records[at] = {"title": title, "cited_by_count": 66}
    return {"results": records}


def _ask(value: object, query: str, **kwargs: Any) -> str:
    return render_document(_doc(value), query=query, **kwargs)


def _page(reply: str) -> str:
    found = PAGE.search(reply)
    assert found, reply
    return found[1]


@pytest.mark.parametrize(("count", "at"), [(200, 194), (2100, 1999), (2100, 2000), (2100, 2095)])
def test_an_unquoted_title_reads_the_record_the_quoted_one_does(count: int, at: int) -> None:
    value = _papers(count, at)
    plain = _ask(value, f"What is the citation count for {TITLE}?")
    quoted = _ask(value, f'What is the citation count for "{TITLE}"?')
    assert f"$.results[{at}]" in plain and '"cited_by_count":66' in plain
    assert _page(plain) == _page(quoted)
    assert not _rows(plain) and len(plain) < 1_500


@pytest.mark.parametrize("regions", [10, 20])  # titles of 132 and 222 characters
def test_a_title_past_ninety_characters_reads_the_record_the_quoted_one_does(regions: int) -> None:
    title = " ".join(
        ["Effects", "of", "quiescent", "cooling", "on", "aquaculture", "yield", "in"]
        + [f"region{k}" for k in range(regions)]
    )
    assert len(title) > 120
    value = _papers(2100, 2095, title)
    plain = _ask(value, f"What is the citation count for {title}?")
    quoted = _ask(value, f'What is the citation count for "{title}"?')
    assert "$.results[2095]" in plain and '"cited_by_count":66' in plain
    assert _page(plain) == _page(quoted)
    assert not _rows(plain) and len(plain) < 1_500


def _regions(name: str) -> dict[str, Any]:
    records = [{"name": f"Region {i}", "revenue": 10 * i, "quarter": i % 4} for i in range(60)]
    records[3]["name"] = name
    return {"results": records}


@pytest.mark.parametrize("query", ["total revenue by quarter", "Total revenue by quarter"])
def test_a_record_named_total_does_not_turn_a_list_question_into_a_lookup(query: str) -> None:
    reply = _ask(_regions("Total"), query)
    assert len(_rows(reply)) == 60 and "$.results[3]" not in reply


def test_a_one_word_name_written_as_the_record_has_it_is_still_a_lookup() -> None:
    total = _ask(_regions("Total"), "revenue of Total")
    assert "$.results[3]" in total and not _rows(total)
    records = [{"name": f"Person {i}", "cited_by_count": i} for i in range(60)]
    records[7]["name"] = "Chad"
    chad = _ask({"results": records}, "citations of Chad")
    assert "$.results[7]" in chad and not _rows(chad)


def test_a_title_two_records_share_shows_both_positions() -> None:
    value = _papers(300, 120)
    value["results"][250] = {"title": TITLE, "cited_by_count": 71}
    reply = _ask(value, f"citation count of {TITLE}")
    assert "$.results[120]" in reply and "$.results[250]" in reply
    assert '"cited_by_count":66' in reply and '"cited_by_count":71' in reply
    assert not _rows(reply)


def test_two_titles_in_one_question_stay_a_list_that_shows_both() -> None:
    # The selection reply keeps only one of two named keys, so two names are not a lookup.
    value = _papers(300, 250)
    value["results"][120]["title"] = "A second distinctive title"
    reply = _ask(value, f"citation count for {TITLE} and A second distinctive title")
    assert "No record names" not in reply
    assert f"[250] cited_by_count: 66 · title: {TITLE}" in _rows(reply)
    assert any(row.startswith("[120] cited_by_count: ") for row in _rows(reply))


def test_a_name_that_is_a_word_of_the_field_asked_keeps_the_list() -> None:
    records = [{"name": f"item {i}", "score": i} for i in range(30)]
    records[4]["name"] = "score"
    reply = _ask({"results": records}, "name and score of each item")
    assert len(_rows(reply)) == 30 and "30 of 30 records shown" in reply


def test_a_name_most_records_carry_is_a_category_not_a_lookup() -> None:
    records = [{"name": "Venue X", "title": f"Paper {i}", "cited_by_count": i} for i in range(60)]
    reply = _ask({"results": records}, "cited_by_count of each paper at Venue X")
    assert len(_rows(reply)) == 60


def test_a_name_inside_a_longer_word_or_number_does_not_read_its_neighbours() -> None:
    records = [{"title": f"Paper {i}", "cited_by_count": i} for i in range(40)]
    reply = _ask({"results": records}, "cited_by_count for Paper 1")
    assert "$.results[1]" in reply and not _rows(reply)
    assert not any(f"$.results[{i}]" in reply for i in range(10, 20))


def test_an_offset_cannot_page_a_question_that_picks_records() -> None:
    value = _papers(200, 194)
    quoted = f'citation count for "{TITLE}"'
    rejected = _ask(value, quoted, offset=5)
    assert "offset=5 is not used" in rejected and "$.results[194]" not in rejected
    assert not _rows(rejected) and len(rejected) < 1_200
    # The same question with no offset, or offset 0, is the selection.
    selection = _ask(value, quoted)
    assert "$.results[194]" in selection
    assert _page(_ask(value, quoted, offset=0)) == _page(selection)
