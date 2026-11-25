"""Only count claims for the requested attribute, at their cited source."""

import pytest

from hearth.evidence import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page


def reply(question: str, entries: list[tuple[str, str]], limit: int = 1400) -> str:
    results = tuple(
        SearchResult(url=f"https://{host}/record", title="Luna ferry") for host, _ in entries
    )
    docs = tuple(page(r.url, text=text) for r, (_, text) in zip(results, entries, strict=True))
    text = render(SearchResponse(query=question, results=results), docs, question, limit)
    assert len(text) <= limit
    return text


def test_show_competing_weights_and_count_a_syndicated_passage_once() -> None:
    q = "What is the maximum weight of the Luna ferry in kilograms?"
    wire = "At the launch the operator reported the maximum weight of the Luna ferry was 2,100 kg."
    entries = [
        ("one.test", wire),
        ("mirror.test", wire),
        ("transport.gov", "Luna ferry maximum weight: 2,100 kg."),
        ("three.test", "Empty weight: 750 kg; maximum weight: 2,200 kg."),
    ]
    text = reply(q, entries)
    line = next(line for line in text.splitlines() if line.startswith("Sources differ"))
    assert "2,100 kg (2 sources" in line and "2,200 kg (1 source" in line
    assert "750" not in line and "transport.gov" in line


@pytest.mark.parametrize("second", ["2011-03-08", "March 9, 2011"])
def test_only_the_release_date_counts(second: str) -> None:
    q = "When was the Luna ferry soundtrack released?"
    entries = [
        ("archive.test", "# Luna ferry soundtrack\n\nRelease date:\n2011-03-08"),
        (
            "catalog.test",
            f"Updated April 12, 2025. The Luna ferry soundtrack was released on {second}.",
        ),
    ]
    text = reply(q, entries)
    assert ("Sources differ" in text) == (second != "2011-03-08")
    if "Sources differ" in text:
        assert "2025" not in next(s for s in text.splitlines() if s.startswith("Sources differ"))


def test_districts_must_be_named_as_districts() -> None:
    q = "The Luna ferry dock is in which city district?"
    entries = [
        ("local.test", "The ferry dock is in the Old Port district."),
        ("city.test", "The new ferry dock lies in the South Bank district, near Riverdale."),
    ]
    line = next(s for s in reply(q, entries).splitlines() if s.startswith("Sources differ"))
    assert "Old Port" in line and "South Bank" in line and "Riverdale" not in line


def test_reconcile_a_shared_imperial_figure_without_voting_on_the_answer() -> None:
    q = "Maximum weight of the ferry in kg?"
    entries = [
        ("catalog.test", "Max. weight: 10,000 lb (4,540 kg)."),
        ("archive.test", "Maximum weight of the ferry is 4,536 kg."),
    ]
    assert "10,000 lb ≈ 4,536 kg." in reply(q, entries)


def test_article_dateline_and_possessive_headline_do_not_create_conflicts() -> None:
    assert "Sources differ" not in reply(
        "When was Luna released?",
        [("a.test", "Luna released on March 8, 2011."), ("b.test", "# Luna review\n\n2014-03-09")],
    )
    assert "Sources differ" not in reply(
        "In which province is the ferry?",
        [
            ("a.test", "It is in Ilam province."),
            ("b.test", "New Ferry In Iran's Mostly Kurdish Ilam Province"),
        ],
    )


def test_show_a_competing_catalog_snippet_when_the_read_shows_only_a_track_list() -> None:
    q = "When was the Luna ferry soundtrack released?"
    results = (
        SearchResult(url="https://artist.test/luna", title="Luna ferry soundtrack"),
        SearchResult(
            url="https://archive.test/luna",
            title="Luna ferry soundtrack",
            snippet="Published on 8 March 2011 by the Luna orchestra.",
        ),
    )
    docs = (
        page(results[0].url, text="The Luna ferry soundtrack was released on March 9, 2011."),
        page(
            results[1].url,
            text="# Luna ferry soundtrack\n\nLuna ferry soundtrack track list and credits.",
        ),
    )
    text = render(SearchResponse(query=q, results=results), docs, q, 1000)
    assert len(text) <= 1000
    assert "Sources differ" in text and "2011-03-08" in text and "2011-03-09" in text
    assert "Snippet: Published on 8 March 2011" in text


def test_count_only_the_requested_model_from_a_multi_model_specification() -> None:
    q = "Luna LX-3 ferry maximum weight kg"
    entries = [
        ("fleet.test", "Max. weight: 10,000 lb (4,540 kg)."),
        (
            "records.test",
            "Weight: (LX-2) maximum weight 8,000 lbs (3,629 kg). "
            "(LX-3) maximum weight 10,000 lbs (4,536 kg).",
        ),
    ]
    line = next(row for row in reply(q, entries).splitlines() if row.startswith("Sources differ"))
    assert "3,629" not in line
    assert "4,540 kg (1 source" in line and "4,536 kg (1 source" in line
    assert "10,000 lb ≈ 4,536 kg." in line


def test_conflicting_values_label_page_and_snippet_even_when_both_pages_were_read() -> None:
    question = "When was the soundtrack released?"
    results = (
        SearchResult(url="https://artist.test/release", title="Soundtrack"),
        SearchResult(
            url="https://archive.test/release",
            title="Soundtrack",
            snippet="The soundtrack was released March 8, 2011.",
        ),
    )
    docs = (
        page(results[0].url, text="The soundtrack was released March 9, 2011."),
        page(results[1].url, text="The soundtrack includes these songs and their credits."),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 1600)
    summary = next(line for line in text.splitlines() if line.startswith("Sources differ"))
    assert "2011-03-08 (1 source [2] search snippet)" in summary
    assert "2011-03-09 (1 source [1] page passage)" in summary
