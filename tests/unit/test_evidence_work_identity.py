"""Evidence counts the paper once even when different editions phrase its figure differently."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.works import work_groups, work_keys
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "What is the maximum weight of the ferry in kilograms?"
PREPRINT = "https://arxiv.org/abs/9912.01234v1"
JOURNAL = "https://journal.example/doi/epdf/10.1234/Result.A"
DOI = "https://doi.org/10.1234/result.a"
FACT = "Maximum weight: 100 kg."
SECOND = "For this vessel the maximum weight was measured at 100 kg."
META = "arXiv:9912.01234v1 · Published DOI: [10.1234/result.a](https://doi.org/10.1234/result.a)"


def summary(entries: list[tuple[str, str]]) -> str:
    results = tuple(SearchResult(url=url, title="Ferry measurements") for url, _ in entries)
    docs = tuple(page(url, text=text) for url, text in entries)
    reply = render(SearchResponse(query=QUESTION, results=results), docs, QUESTION, 6000)
    return next((line for line in reply.splitlines() if line.startswith("Sources differ")), "")


@pytest.mark.parametrize(
    "copies",
    [
        [(DOI, FACT), (JOURNAL, SECOND)],
        [
            ("https://journal.example/record", f"# Measurements\n\nDOI: {DOI}\n\n{FACT}"),
            (DOI, SECOND),
        ],
        [(PREPRINT, f"# Measurements\n\n{META}\n\n{FACT}"), (JOURNAL, SECOND)],
        [("https://one.example/measure", FACT), ("https://mirror.test/copy", FACT)],
    ],
)
def test_copies_supply_only_one_witness(copies: list[tuple[str, str]]) -> None:
    assert "100 kg (1 source " in summary(
        [*copies, ("https://rival.test/", "Max. weight: 110 kg.")]
    )


def test_editions_alone_cannot_establish_a_cross_source_conflict() -> None:
    assert not summary([(DOI, FACT), (JOURNAL, "Maximum weight: 110 kg.")])


def test_an_article_mentioning_the_doi_of_another_study_is_a_distinct_witness() -> None:
    news = "https://separate.test/story"
    other = f"{SECOND}\n\n## References\n\nPrior study: {DOI}"
    assert "100 kg (2 sources " in summary(
        [(JOURNAL, FACT), (news, other), ("https://rival.test/", "Max. weight: 110 kg.")]
    )


@pytest.mark.parametrize("preceding", ["", "pmc: PMC45\n\n"])
def test_unread_preprint_listing_and_catalog_use_their_own_record_identifiers(
    preceding: str,
) -> None:
    # The last row is the only bridge between the preprint and the published work.
    catalog = page(
        "https://catalog.test/123",
        text=f"# Measurements\n\nPubMed PMID 123 · Journal\n\n{preceding}doi: 10.1234/result.a",
    )
    bridge = page(PREPRINT, text=f"# Measurements\n\n{META}")
    entries = {
        0: work_keys(PREPRINT.replace("/abs/", "/pdf/"), None),
        1: work_keys(JOURNAL, None),
        2: work_keys("https://index.test/1", None, "Paper · arXiv:9912.01234 · Preprint."),
        3: work_keys(catalog.url, catalog),
        4: work_keys("https://other.test/4", None, "Another experiment cited arXiv:9912.01234."),
        5: work_keys(PREPRINT, bridge),
    }
    assert work_groups(entries) == {0: 0, 1: 0, 2: 0, 3: 0, 4: 4, 5: 0}


def test_unread_listings_with_the_same_boilerplate_are_distinct_works() -> None:
    snippet = "Read the full article."
    first = work_keys(DOI, None, snippet)
    second = work_keys("https://doi.org/10.1234/other", None, snippet)
    assert work_groups({0: first, 1: second}) == {0: 0, 1: 1}
