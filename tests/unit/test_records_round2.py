"""Phrasings the 2026-11-26 health, research and fresh-facts re-runs used, with their twins
that must name nothing: drugs, labels, shortages, recalls, trials, PubMed, rates, papers
and releases."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.records_drugs import Drug, drugs
from hearth.records_fda import labels, recalls, shortages
from hearth.records_fresh import rates
from hearth.records_health import pubmed, trials
from hearth.records_papers import papers
from hearth.records_releases import releases

TODAY = date(2026, 11, 26)
H6 = (
    "FDA label sertraline Zoloft recommended starting dose adults MDD and boxed warning; "
    "escitalopram Lexapro starting dose and boxed warning"
)


def controls(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


@pytest.mark.parametrize(
    ("question", "named"),
    [
        (H6, (Drug("sertraline", "Zoloft"), Drug("escitalopram", "Lexapro"))),
        ("Compare the usual adult starting dose and the boxed warnings of sertraline and "
         "escitalopram from their current FDA labels.",
         (Drug("sertraline"), Drug("escitalopram"))),
        ("Does the FDA label for apixaban warn about taking it with ibuprofen or other NSAIDs?",
         (Drug("apixaban"),)),
        ("FDA label Eliquis apixaban warning NSAIDs ibuprofen", (Drug("apixaban", "Eliquis"),)),
        ("Zoloft (sertraline) label dosing", (Drug("sertraline", "Zoloft"),)),
        ("FDA drug shortage list amoxicillin oral suspension current status",
         (Drug("amoxicillin"),)),
    ],
)  # fmt: skip
def test_drugs_are_named_only_where_the_wording_places_them(
    question: str, named: tuple[Drug, ...]
) -> None:
    assert drugs(question) == named


@pytest.mark.parametrize(
    "question",
    [
        "What is the boxed warning?",
        "starting dose and boxed warning for adults",
        "Which label and boxed warning rules does the FDA apply?",
        "Drug recalls the FDA has published in the last 30 days for blood pressure medicines",
        "How do I read the current FDA label?",
        "Does the label warn about NSAIDs?",
    ],
)
def test_no_word_of_the_questions_grammar_is_a_drug(question: str) -> None:
    assert drugs(question) == ()


def test_two_drugs_give_two_labels_each_by_its_own_name() -> None:
    sertraline, escitalopram = labels(H6, TODAY)
    assert 'openfda.brand_name:"zoloft"' in controls(sertraline.url)["search"]
    assert 'openfda.generic_name:"sertraline"' in controls(sertraline.url)["search"]
    assert 'openfda.generic_name:"escitalopram"' in controls(escitalopram.url)["search"]
    assert sertraline.title.endswith("· Zoloft (sertraline)")
    # The word "and" never reaches the search (health run, H6).
    assert all('"and"' not in controls(r.url)["search"] for r in (sertraline, escitalopram))


@pytest.mark.parametrize(
    ("question", "names"),
    [
        ("Is there a current FDA shortage listing for amoxicillin oral suspension? Status, the "
         "date it was last updated, and the reason given.", "amoxicillin"),
        ("FDA drug shortage list amoxicillin oral suspension current status", "amoxicillin"),
        ("Is Adderall on the FDA drug shortages list?", "Adderall"),
    ],
)  # fmt: skip
def test_a_shortage_question_names_the_fda_shortage_reports(question: str, names: str) -> None:
    (record,) = shortages(question, TODAY)
    assert record.url.startswith("https://api.fda.gov/drug/shortages.json?")
    assert record.title.endswith(names) and controls(record.url)["sort"] == "update_date:desc"


@pytest.mark.parametrize(
    "question",
    [
        "Is there a nursing shortage in California hospitals?",
        "Why do drug shortages happen?",
        "FDA shortage of baby formula in 2022",
    ],
)
def test_other_shortage_questions_name_nothing(question: str) -> None:
    assert shortages(question, TODAY) == ()


def test_a_drug_class_lists_the_window_unfiltered_and_says_so() -> None:
    question = (
        "Drug recalls the FDA has published in the last 30 days for blood pressure medicines: "
        "product, company, reason, recall class and date."
    )
    (record,) = recalls(question, TODAY)
    assert "all drugs, not filtered to blood pressure medicines" in record.title
    assert controls(record.url)["search"] == "report_date:[20261027 TO 20261126]"
    (named,) = recalls("FDA recalls of losartan or valsartan in the last 90 days", TODAY)
    search = controls(named.url)["search"]
    assert (
        'product_description:"losartan"' in search and 'product_description:"valsartan"' in search
    )


@pytest.mark.parametrize(
    ("question", "ages"),
    [
        ("Clinical trials currently recruiting adults with type 1 diabetes within 50 miles of "
         "Boston, MA", "ages:adult"),
        ("Clinical trials recruiting adults with type 1 diabetes near Boston MA, phase, sponsor",
         "ages:adult"),
        ("recruiting clinical trials for type 1 diabetes near Boston, MA", None),
    ],
)  # fmt: skip
def test_the_health_runs_trial_wordings_name_the_registry_search(
    question: str, ages: str | None
) -> None:
    (record,) = trials(question, TODAY)
    asked = controls(record.url)
    assert asked["query.cond"] == "type 1 diabetes" and asked.get("aggFilters") == ages
    assert asked["filter.geo"] == "distance(42.33855,-71.01825,50mi)"


@pytest.mark.parametrize(
    "question",
    [
        "Clinical trials recruiting adults with type 1 diabetes near Boston",
        "How are adults recruited into type 1 diabetes trials?",
    ],
)
def test_trial_twins_without_a_named_place_name_nothing(question: str) -> None:
    assert trials(question, TODAY) == ()


@pytest.mark.parametrize(
    ("question", "term", "size"),
    [
        ("The three most recent randomized controlled trials on semaglutide and heart failure "
         "indexed in PubMed: title, journal, publication date and identifier.",
         'semaglutide[ti] AND "heart failure"[ti] AND "randomized controlled trial"[pt]', "3"),
        ("Most recent randomized controlled trials of semaglutide in heart failure indexed in "
         "PubMed", 'semaglutide[ti] AND "heart failure"[ti] AND "randomized controlled trial"[pt]',
         "5"),
        ("PubMed meta-analyses on tirzepatide since 2024",
         'tirzepatide[ti] AND "meta-analysis"[pt] AND 2024:3000[dp]', "5"),
    ],
)  # fmt: skip
def test_a_question_asked_of_pubmed_names_its_search(question: str, term: str, size: str) -> None:
    (record,) = pubmed(question, TODAY)
    asked = controls(record.url)
    assert asked["term"] == term and asked["retmax"] == size and asked["retmode"] == "json"


@pytest.mark.parametrize(
    "question",
    [
        "How many randomized trials were included in the 2026 Cochrane review of vitamin D?",
        "What is PubMed?",
        "Most recent trials of semaglutide in heart failure",
    ],
)
def test_pubmed_twins_name_nothing(question: str) -> None:
    assert pubmed(question, TODAY) == ()


def test_two_currency_pairs_in_words_read_both_series_in_one_ecb_record() -> None:
    question = (
        "current US dollar to euro and US dollar to Japanese yen exchange rate, and ECB euro "
        "reference rate USD latest"
    )
    (record,) = rates(question, TODAY)
    assert "/EXR/D.USD+JPY.EUR.SP00.A?" in record.url
    assert rates("Why did the euro and the US dollar fall against the yen in 2022?", TODAY) == ()


def test_titles_joined_by_versus_are_papers_and_names_are_authors() -> None:
    versus = "citation count of Attention Is All You Need versus Deep Residual Learning for Image"
    titles = [r.title for r in papers(versus + " Recognition", TODAY)]
    assert titles == [
        "OpenAlex's own record of the paper · Attention Is All You Need",
        "OpenAlex's own record of the paper · Deep Residual Learning for Image Recognition",
    ]
    three = papers(
        "Yoshua Bengio's h-index and total citations, compared with Geoffrey Hinton's and Yann "
        "LeCun's; state the source and the date for each number.",
        TODAY,
    )
    assert [r.title.rsplit(" · ", 1)[1] for r in three] == [
        "Yoshua Bengio",
        "Geoffrey Hinton",
        "Yann LeCun",
    ]
    # A title is never an author, even alone.
    assert all(
        "author" not in r.title for r in papers("citations of Deep Residual Learning", TODAY)
    )


@pytest.mark.parametrize(
    ("question", "address"),
    [
        ("[private text removed]", "https://pypi.org/pypi/fastapi/json"),
        ("latest stable release of the npm package @playwright/test",
         "https://registry.npmjs.org/@playwright%2Ftest/latest"),
        ("current release of kubernetes-sigs/gateway-api on GitHub",
         "https://api.github.com/repos/kubernetes-sigs/gateway-api/releases/latest"),
    ],
)  # fmt: skip
def test_a_latest_release_question_names_the_projects_own_record(
    question: str, address: str
) -> None:
    (record,) = releases(question, TODAY)
    assert record.url == address


@pytest.mark.parametrize(
    "question",
    [
        "Kubernetes Gateway API current stable version release notes release date",
        "What is the newest stable release of FastAPI listed by the project?",
        "What weekly download count does npm's latest completed seven-day downloads endpoint "
        "report for zod?",
        "Which UUID version is the latest one in PostgreSQL 18?",
    ],
)
def test_release_twins_name_nothing(question: str) -> None:
    assert releases(question, TODAY) == ()
