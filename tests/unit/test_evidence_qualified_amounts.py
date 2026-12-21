"""A charge stated for the asked population without a currency sum is an amount for that
question (evidence.render; docs/DESIGN.md section 10).

"The Luna ferry boarding fee for students is waived with a school ID" answers a question about
the student boarding fee, and the general "$20 per passenger" beside it must not hide it. The
same words about parking, about another population or negated state something else.
"""

from itertools import product

import pytest

from hearth.answers.evidence import compose
from hearth.answers.evidence.values import has_amount
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "What is the Luna ferry boarding fee for students?"
GENERAL = "The standard Luna ferry boarding fee is $20 per passenger."


def _render(bodies: list[str], question: str = QUESTION, size: int = 8000) -> str:
    results = tuple(
        SearchResult(url=f"https://luna.test/fares/{i}", title="Luna ferry boarding fees")
        for i, _ in enumerate(bodies)
    )
    docs = tuple(page(r.url, text=text) for r, text in zip(results, bodies, strict=True))
    return compose.render(SearchResponse(query=question, results=results), docs, question, size)


def _student(phrase: str) -> str:
    return f"The Luna ferry boarding fee for students is {phrase} with a school ID."


@pytest.mark.parametrize("layout", ["same page", "separate pages"])
@pytest.mark.parametrize("phrase", ["waived", "free", "zero", "USD 15", "₹150", "$0"])
def test_the_requested_populations_charge_is_shown_beside_the_general_price(
    layout: str, phrase: str
) -> None:
    for order, size in product((1, -1), (1400, 4000, 8000)):
        sentences = [GENERAL, _student(phrase)][::order]
        bodies = ["\n\n".join(sentences)] if layout == "same page" else sentences
        text = _render(bodies, size=size)
        assert f"fee for students is {phrase} with a school ID" in text, (order, size, text)
        assert "$20 per passenger" in text, (order, size, text)


@pytest.mark.parametrize(
    "unrelated",
    [
        "Parking at the Luna terminal is free.",
        "The Luna ferry boarding fee for students includes free Wi-Fi.",
        "Students boarding the Luna ferry receive a free coffee.",
        "The Luna ferry boarding fee for non-students is waived.",
        "The boarding fee is waived for all passengers other than students.",
        "The boarding fee is waived for everyone excluding students.",
        "Boarding fee waived for staff, students excluded.",
        "Students boarding the Luna ferry have their bag fee waived.",
        "Parking is free for students with a school ID.",
        "Free shipping on souvenirs for students.",
        "The Luna ferry boarding fee for children is waived with a guardian.",
        "The Luna ferry boarding fee for students is not waived.",
        "The Luna ferry boarding fee is waived for children, but students pay in full.",
        "Students ride the Luna ferry shuttle bus at no charge.",
        # A waiver the page only mentions is not a charge it states (test_evidence_whole).
        "A boarding fee waiver may apply to some categories of students.",
    ],
)
def test_a_sentence_about_another_obligation_or_population_is_not_an_amount(
    unrelated: str,
) -> None:
    for layout in ("same page", "separate pages"):
        bodies = [GENERAL + "\n\n" + unrelated] if layout == "same page" else [GENERAL, unrelated]
        text = _render(bodies)
        assert "$20 per passenger" in text
        assert unrelated not in text, (layout, text)


def test_the_qualification_does_not_hide_other_amounts_of_the_asked_population() -> None:
    text = _render([GENERAL + "\n\n" + _student("waived") + "\n\nA bicycle costs $3 to board."])
    assert "fee for students is waived with a school ID" in text
    assert "$20 per passenger" in text


def test_a_question_without_a_population_does_not_admit_an_exemption() -> None:
    # Nobody asked about students: the old rule keeps the page that states the price.
    text = _render([GENERAL, _student("waived")], question="What is the Luna ferry boarding fee?")
    assert "$20 per passenger" in text
    assert "waived" not in text


def test_a_page_that_only_states_the_exemption_is_still_shown() -> None:
    text = _render([_student("waived")])
    assert "fee for students is waived with a school ID" in text


@pytest.mark.parametrize(
    "text",
    [
        "The Luna ferry boarding fee for students is waived with a school ID.",
        "Boarding fees: students ride free with a school ID.",
        "Students pay no fee to board the Luna ferry.",
        "The boarding fee for a student is zero.",
        "The boarding fee is waived for students.",
        "| Student boarding fee | Free with school ID |",
    ],
)
def test_a_charge_stated_for_the_population_and_obligation_is_an_amount(text: str) -> None:
    assert not has_amount("money", text)
    assert has_amount("money", text, QUESTION)


@pytest.mark.parametrize(
    "text",
    [
        "Parking for students is free.",
        "The boarding fee for children is waived.",
        "The boarding fee for students is not waived.",
        "Students never get the boarding fee waived.",
        "Boarding is free for children, but students pay in full.",
        "Free shipping for students.",
        "The boarding fee for students is waived per month.",
        "A boarding fee waiver may apply to some categories of students.",
    ],
)
def test_another_obligation_population_negation_or_unit_is_not_an_amount(text: str) -> None:
    question = "What is the Luna ferry boarding fee per trip for students?"
    assert not has_amount("money", text, question)


def test_the_unit_the_question_names_ties_the_qualification() -> None:
    question = "What is the Luna ferry boarding fee per trip for students?"
    assert has_amount("money", "The boarding fee for students is waived per trip.", question)
    assert has_amount("money", "The boarding fee for students is waived.", question)


@pytest.mark.parametrize(
    "text", ["USD 15", "₹150", "INR 150", "15 CAD", "€ 12", "₩9,000", "Rs. 150"]
)
def test_a_sum_in_another_currency_is_an_amount(text: str) -> None:
    assert has_amount("money", f"The boarding fee is {text} per passenger.")


@pytest.mark.parametrize("text", ["USD", "15 passengers", "the INR column", "Rs", "waived"])
def test_no_sum_is_not_an_amount_without_a_requested_population(text: str) -> None:
    assert not has_amount("money", f"The boarding fee is {text}.")


def test_a_place_named_after_for_does_not_select_another_groups_waiver() -> None:
    perk = "Admission to the Luna museum is free for children under 12."
    text = _render(
        ["Adult admission to the Luna museum is $15.", perk],
        question="What is the admission fee for the Luna museum?",
    )
    assert "$15" in text and perk not in text
