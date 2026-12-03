"""Only count claims for the requested attribute, at their cited source."""

import pytest

from hearth.answers.evidence.compose import render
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


def test_current_release_dates_do_not_conflict_with_earlier_versions() -> None:
    question = "What is the latest released version of Garnet and its release date?"
    results = (
        SearchResult(url="https://garnet.test/release", title="Garnet 4.2.1"),
        SearchResult(
            url="https://archive.test/history",
            title="Previous versions of Garnet",
            snippet="Garnet 1.0.1 released on 8 March 2011; Garnet 1.0.0 released on 3 May 2010.",
        ),
        SearchResult(url="https://catalog.test/old", title="Garnet 2.0.0"),
    )
    docs = (
        page(results[0].url, text="# Garnet 4.2.1\n\n**Release date:** Oct. 25, 2026"),
        page(results[1].url, text="Earlier documentation for Garnet."),
        page(results[2].url, text="Garnet 2.0.0 was released on 9 October 2020."),
    )
    text = render(SearchResponse(query=question, results=results), docs, question, 2200)
    assert "Sources differ" not in text
    assert text.count("**Release date:** Oct. 25, 2026") == 1


def test_disagreement_about_the_same_current_release_date_still_prints() -> None:
    text = reply(
        "What is the latest version of Garnet and its release date?",
        [
            ("one.test", "# Garnet 4.2.1\n\nRelease date: March 8, 2026"),
            ("two.test", "The latest version of Garnet is 4.2.1, released on March 9, 2026."),
            ("old.test", "Garnet 1.0.0, released on March 8, 2011."),
        ],
        2200,
    )
    line = next(s for s in text.splitlines() if s.startswith("Sources differ"))
    assert "2026-03-08" in line and "2026-03-09" in line and "2011" not in line


def test_undifferentiated_dates_under_a_latest_releases_heading_do_not_conflict() -> None:
    text = reply(
        "When was the latest Garnet release?",
        [
            ("one.test", "The latest Garnet release date is March 8, 2026."),
            (
                "two.test",
                "# Latest Garnet releases\n\n- Released March 8, 2026\n- Released March 7, 2025",
            ),
        ],
    )
    assert "Sources differ" not in text


def test_a_release_date_can_take_its_version_from_the_listing_title() -> None:
    q = "When was Garnet 2.0.1 released?"
    results = tuple(
        SearchResult(url=f"https://{host}.test/r", title=title, snippet=snippet)
        for host, title, snippet in (
            ("one", "Garnet 2.0.1 release", "Release date: March 8, 2026"),
            ("two", "Garnet 2.0.1 release", "Release date: March 9, 2026"),
            ("old", "Garnet 1.2.1 release", "Release date: March 3, 2011"),
        )
    )
    text = render(SearchResponse(query=q, results=results), [], q, 1800)
    line = next(s for s in text.splitlines() if s.startswith("Sources differ"))
    assert "2026-03-08" in line and "2026-03-09" in line and "2011" not in line


def test_two_publishers_claim_different_versions_are_current_for_one_project() -> None:
    q = "What is the latest version of Garnet and its release date?"
    text = reply(
        q,
        [
            ("one.test", "The latest Garnet version is 4.3, released on March 8, 2026."),
            ("two.test", "The current Garnet version is 4.4, released on March 9, 2026."),
            ("other.test", "The latest Opal version is 7.5, released on March 7, 2024."),
        ],
        2200,
    )
    line = next(s for s in text.splitlines() if s.startswith("Sources differ"))
    assert "version 4.3" in line and "version 4.4" in line and "7.5" not in line


def test_repeated_label_at_two_positions_appears_once_in_that_sections_quote() -> None:
    q = "What is the latest released version of Garnet and its release date?"
    label = "**Release date:** Oct. 25, 2026"
    text = reply(
        q,
        [
            ("one.test", f"# Garnet 4.2.1\n\n{label}\n\nA signed bundle is available.\n\n{label}"),
            ("two.test", "Garnet is used for bundling builds."),
        ],
        2000,
    )
    assert text.count(label) == 1


def test_a_list_of_latest_releases_does_not_assert_each_edition_is_current() -> None:
    q = "What is the latest version of Garnet and its release date?"
    text = reply(
        q,
        [
            (
                "one.test",
                "# Latest Garnet releases\n\n- Garnet 4.2.1, released on March 8, 2026."
                "\n- Garnet 3.3.0, released on June 1, 2025.",
            ),
            ("two.test", "The latest Garnet version is 4.2.1, released on March 8, 2026."),
        ],
        2500,
    )
    assert "Sources differ" not in text
