"""A source citation identifies the page; the requested fact lives in its body."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.passages.select import select
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

URL = "https://example.org/manual"
TEXT = (
    "**Bulletin:**\n\n42\n\n# Workshop manual\n\n## Equipment\n\nA crank and a wheel."
    "\n\n## Reversible cycles\n\nThe reversible cycles are rinse and spin."
    "\n\n## Maintenance\n\n" + "Clean the drum before storage. " * 60
)


def reply(question: str, text: str = TEXT, title: str = "Bulletin 42: Workshop manual") -> str:
    doc = page(URL, text=text).model_copy(update={"title": title})
    listing = SearchResult(url=URL, title=doc.title, snippet=question)
    output = render(SearchResponse(query=question, results=(listing,)), [doc], question, 1200)
    assert len(output) <= 1200
    return output


@pytest.mark.parametrize(
    "question",
    [
        "Which cycles are reversible according to Bulletin 42?",
        "Which cycles are reversible (Bulletin 42)?",
        "Bulletin 42: which cycles are reversible?",
        "According to Bulletin 42, which cycles are reversible?",
    ],
)
def test_citing_an_identifier_gets_the_answer_from_the_page_it_identifies(question: str) -> None:
    result = reply(question)
    assert "The reversible cycles are rinse and spin." in result
    assert "**Bulletin:**" not in result
    assert "No passage shown" not in result


def test_a_request_for_the_identifier_still_quotes_the_field() -> None:
    assert "**Bulletin:**\n\n42" in reply("What is the bulletin number?")


def test_a_citation_to_a_different_source_still_counts_as_missing() -> None:
    assert "No passage shown" in reply("Which cycles are reversible according to Bulletin 420?")
    other = TEXT.replace("**Bulletin:**\n\n42", "**Bulletin:**\n\n41")
    for title in ("Bulletin 42: A review", "Bulletin 42", "Bulletin 42 | Archive"):
        assert "No passage shown" in reply(
            "Which cycles are reversible according to Bulletin 42?", other, title
        )


def test_same_question_finds_the_section_on_a_reading_with_a_linked_identifier() -> None:
    question = "According to Bulletin 42, which cycles are reversible?"
    text = TEXT.replace("\n42\n", "\n[42](https://example.org/id/42)\n")
    assert "The reversible cycles are rinse and spin." in select(text, question, 240).text


def test_supplied_field_value_cannot_exclude_the_rest_of_a_reading() -> None:
    question = "Which reversible cycles does Bulletin 42 describe?"
    assert "rinse and spin" in reply(question)
