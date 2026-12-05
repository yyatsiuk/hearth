"""Which OpenAlex and ClinicalTrials.gov records answer a question; real phrasings and misses."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.answers.records.health import trials
from hearth.answers.records.papers import papers

TODAY = date(2026, 11, 26)
OA = "https://api.openalex.org/"


def controls(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


@pytest.mark.parametrize(
    ("question", "address", "asked"),
    [
        (
            "Yoshua Bengio h-index and total citations",
            OA + "authors",
            {"search": "Yoshua Bengio", "sort": "cited_by_count:desc"},
        ),
        ("What is Geoffrey Hinton's h-index?", OA + "authors", {"search": "Geoffrey Hinton"}),
        ("How many citations does Yann LeCun have?", OA + "authors", {"search": "Yann LeCun"}),
        (
            "most cited papers on retrieval-augmented generation since 2023",
            OA + "works",
            {
                "filter": "title_and_abstract.search:retrieval-augmented generation,"
                "from_publication_date:2023-01-01",
                "sort": "cited_by_count:desc",
            },
        ),
        (
            "Which highly cited studies about CRISPR off-target effects appeared in 2024?",
            OA + "works",
            {
                "filter": "title_and_abstract.search:CRISPR off-target effects,"
                "from_publication_date:2024-01-01,to_publication_date:2024-12-31"
            },
        ),
        (
            'How many citations does "Attention Is All You Need" have?',
            OA + "works",
            {"filter": "title.search:Attention Is All You Need"},
        ),
        (
            "which papers cite ReAct: Synergizing Reasoning and Acting in Language Models the most",
            OA + "works",
            {"filter": "title.search:ReAct Synergizing Reasoning and Acting in Language Models"},
        ),
        ("Who are the authors of 10.1145/3292500.3330701?", "https://doi.org/10.1145/", {}),
    ],
)
def test_plain_paper_questions_name_openalex_records(
    question: str, address: str, asked: dict[str, str]
) -> None:
    (record,) = papers(question, TODAY)
    assert record.url.startswith(address) and record.title.startswith("OpenAlex's own ")
    assert asked.items() <= controls(record.url).items()


@pytest.mark.parametrize(
    "question",
    [
        # A hard-task panel question: Google Scholar's number is not OpenAlex's.
        "On November 23, 2026, what h-index did Google Scholar display in the Since 2021 "
        "column of Yoshua Bengio's own statistics box?",
        "Semantic Scholar citation count for Attention Is All You Need",
        "What is the h-index?",
        "papers citing BERT",
        "In Table 2 of Attention Is All You Need, what WMT14 English-to-French BLEU score "
        "does Transformer (big) achieve?",
        "How many randomized trials did the 2024 Xu et al. meta-analysis of creatine and "
        "adult cognition include?",
        "Sources cited in the EU AI Act",
        "In 17 USC §107, what does the third fair-use factor ask a court to consider?",
    ],
)
def test_other_questions_name_no_paper_record(question: str) -> None:
    assert papers(question, TODAY) == ()


def test_the_works_citing_a_paper_follow_from_its_own_record() -> None:
    (record,) = papers("Which papers cite 'Attention Is All You Need' the most?", TODAY)
    assert record.follow is not None
    reading = (
        "# OpenAlex · title.search:Attention Is All You Need\n\nAs of 2026-11-26 UTC\n\n"
        "[Attention Is All You Need](https://openalex.org/W1) · 6000 citations · 2017-06-12"
        " · same title and first author: [preprint](https://openalex.org/W2), 900 citations"
    )
    citing = record.follow(reading)
    assert citing is not None and citing.title.startswith("OpenAlex's own list of works citing")
    assert controls(citing.url) == {
        "filter": "cites:W1|W2",
        "sort": "cited_by_count:desc",
        "per-page": "8",
    }
    # The conference version on its own line (another first-author id) is cited too.
    two = reading + "\n\n[Attention Is All You Need](https://openalex.org/W3) · 50 citations"
    assert record.follow(two) is not None
    assert controls(record.follow(two).url)["filter"] == "cites:W1|W2|W3"  # type: ignore[union-attr]
    # Another paper first in the record: not the paper asked for, so no list of its citers.
    assert record.follow(reading.replace("Attention Is All You Need]", "Attention Span]")) is None


@pytest.mark.parametrize(
    ("question", "addresses"),
    [
        (
            "status and primary completion date of clinical trial NCT04368728",
            ("https://clinicaltrials.gov/study/NCT04368728",),
        ),
        (
            "Compare NCT04368728 and nct04470427 enrollment",
            (
                "https://clinicaltrials.gov/study/NCT04368728",
                "https://clinicaltrials.gov/study/NCT04470427",
            ),
        ),
    ],
)
def test_a_trial_number_names_its_study_record(question: str, addresses: tuple[str, ...]) -> None:
    found = trials(question, TODAY)
    assert tuple(r.url for r in found) == addresses
    assert all(r.title.startswith("ClinicalTrials.gov's own record · NCT") for r in found)


@pytest.mark.parametrize(
    ("question", "condition", "place", "miles"),
    [
        ("recruiting clinical trials for type 1 diabetes near Boston, MA", "type 1 diabetes",
         "Boston, MA", 50),
        ("Which trials for multiple sclerosis are recruiting near Seattle, Washington?",
         "multiple sclerosis", "Seattle, WA", 50),
        ("enrolling lung cancer trials within 25 miles of Houston, TX", "lung cancer",
         "Houston, TX", 25),
        ("Are there recruiting studies on migraine near Denver, Colorado?", "migraine",
         "Denver, CO", 50),
    ],
)  # fmt: skip
def test_recruiting_trials_near_a_place_name_the_registry_search(
    question: str, condition: str, place: str, miles: int
) -> None:
    (record,) = trials(question, TODAY)
    asked = controls(record.url)
    assert record.url.startswith("https://clinicaltrials.gov/api/v2/studies?")
    assert asked["query.cond"] == condition and asked["filter.overallStatus"] == "RECRUITING"
    assert asked["filter.geo"].startswith("distance(") and asked["filter.geo"].endswith(
        f",{miles}mi)"
    )
    assert record.title.endswith(f"{condition} within {miles} mi of {place}")


@pytest.mark.parametrize(
    "question",
    [
        "How many randomized trials were included in the 2026 Cochrane review of vitamin D "
        "to prevent acute respiratory infections in children up to five?",
        "recruiting clinical trials for type 1 diabetes",
        "Recruiting clinical trials near Boston",
        "Which trials for multiple sclerosis completed in 2024?",
        "Is the NCT number format eight digits?",
        "How many randomized trials did the 2024 Xu et al. meta-analysis of creatine include?",
    ],
)
def test_other_questions_name_no_trial_record(question: str) -> None:
    assert trials(question, TODAY) == ()
