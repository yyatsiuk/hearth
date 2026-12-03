"""A record the call named is listed only when its reading is what was asked (evidence_checks)."""

import pytest

from hearth.answers.evidence.checks import matches
from hearth.answers.evidence.compose import render
from hearth.answers.evidence.official import PRIMARY_MARK
from hearth.answers.records.fda import LABEL_TITLE
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

LABEL = "https://api.fda.gov/drug/label.json?search=x&sort=effective_time%3Adesc&limit=1"
AUTHORS = "https://api.openalex.org/authors?search=Deep+Residual+Learning"
PAPER = "https://api.openalex.org/works?filter=title.search%3AAttention&per-page=5"
OTHER = "https://docs.example.com/answer"


def label_reading(generic: str, brand: str) -> str:
    return (
        f"# {brand} · Example Labeler\n\nopenFDA drug label · Generic name: {generic} · "
        f"Brand name: {brand} · effective 2026-11-05 · version 2\n\n**Boxed warning**: ..."
    )


@pytest.mark.parametrize(
    ("asked", "generic", "brand", "listed"),
    [
        ("sertraline", "SERTRALINE HYDROCHLORIDE", "ZOLOFT", True),
        ("Zoloft (sertraline)", "SERTRALINE HYDROCHLORIDE", "ZOLOFT", True),
        ("apixaban", "APIXABAN", "ELIQUIS, ELIQUIS SPRINKLE", True),
        # The record of 2026-11-26: the "drug" "and" matched a combination's name.
        ("and", "LEVONORGESTREL AND ETHINYL ESTRADIOL", "not supplied", False),
        ("escitalopram", "LEVONORGESTREL AND ETHINYL ESTRADIOL", "Levonest", False),
    ],
)
def test_a_label_is_listed_only_when_its_names_are_the_drug_asked_for(
    asked: str, generic: str, brand: str, listed: bool
) -> None:
    title = PRIMARY_MARK + LABEL_TITLE + asked
    assert matches(LABEL, title, page(LABEL, text=label_reading(generic, brand))) is listed


@pytest.mark.parametrize(
    ("url", "title", "reading", "listed"),
    [
        (AUTHORS, "OpenAlex's own author record · Deep Residual Learning",
         "# OpenAlex authors\n\nNo matching authors.", False),
        (AUTHORS, "OpenAlex's own author record · Geoffrey Hinton",
         "[Geoffrey E. Hinton](https://openalex.org/A1) · h-index 180", True),
        (AUTHORS, "OpenAlex's own author record · Yann LeCun",
         "[Yann Dauphin](https://openalex.org/A2) · h-index 40", False),
        (PAPER, "OpenAlex's own record of the paper · Attention Is All You Need",
         "[Attention Is All You Need](https://openalex.org/W1) · 6000 citations", True),
        (PAPER, "OpenAlex's own record of the paper · Attention Is All You Need",
         "[Attention Is Not Explanation](https://openalex.org/W9) · 900 citations", False),
        ("https://clinicaltrials.gov/study/NCT04368728",
         "ClinicalTrials.gov's own record · NCT04368728",
         "ClinicalTrials.gov study NCT04470427 · Completed", False),
        # An empty shortage list answers the question: it stays.
        ("https://api.fda.gov/drug/shortages.json?search=x&limit=10",
         "openFDA's own drug shortage reports · amoxicillin",
         "openFDA has no drug shortage report matching this search", True),
    ],
)  # fmt: skip
def test_records_fetched_by_a_name_are_checked_against_their_reading(
    url: str, title: str, reading: str, listed: bool
) -> None:
    assert matches(url, PRIMARY_MARK + title, page(url, text=reading)) is listed


def test_a_record_that_is_not_what_was_asked_leaves_the_reply_to_the_other_sources() -> None:
    question = "citation count of Attention Is All You Need versus Deep Residual Learning"
    response = SearchResponse(
        query=question,
        results=(
            SearchResult(
                title=PRIMARY_MARK + "OpenAlex's own author record · Deep Residual Learning",
                url=AUTHORS,
            ),
            SearchResult(title="Citation counts of famous papers", url=OTHER),
        ),
    )
    docs = (
        page(AUTHORS, text="# OpenAlex authors\n\nNo matching authors."),
        page(OTHER, text="Attention Is All You Need has 170,000 citations on one index. " * 5),
    )
    text = render(response, docs, question, 3000)
    assert "No matching authors" not in text and PRIMARY_MARK not in text
    assert "[1] Citation counts of famous papers" in text
