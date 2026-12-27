"""A question that names the page it asks is searched for its subject, not for the page's name."""

import pytest

from hearth.answers.passages.own_name import own_question
from hearth.daemon.early_reads import standing_passage
from hearth.models import Document
from hearth.output.document import render_document
from hearth.reading.focus import Focus
from tests.support.early_calls import page

_TITLE = "Tidal Motion in Narrow Harbour Basins"
_ADDRESS = "https://docs.example.org/basins/tidal-motion"
_FACT = "For the surge, sum the readings and apply the Ferrel correction as before."
_ASKED = "which correction is applied after summing readings to bound the surge?"
_BODY = "Gulls sit on the breakwater while the ferries wait. " * 14


def _paper() -> Document:
    """A long paper with its title at the head of every page, as a journal prints it."""
    pages = [
        f"{_TITLE.upper()} {n}\n\nThe motion in narrow basin {n} is bound to the harbour. {_BODY}"
        for n in range(1, 60)
    ]
    pages.insert(41, f"{_BODY}\n\n{_FACT}\n\n{_BODY}")
    return page("\n\n".join(pages)).model_copy(
        update={"url": _ADDRESS, "final_url": _ADDRESS, "title": f"{_TITLE} | Example Press"}
    )


@pytest.mark.parametrize(
    "question",
    [
        f"In the paper '{_TITLE}', {_ASKED}",
        f"According to “{_TITLE}”, {_ASKED}",
        f"{_TITLE}: {_ASKED}",
        f"Read {_ADDRESS}. In the paper '{_TITLE}', {_ASKED}",
    ],
)
def test_the_fact_is_shown_when_the_question_names_the_page(question: str) -> None:
    reply = render_document(_paper(), query=question)

    assert _FACT in reply
    assert "does not contain" not in reply


@pytest.mark.parametrize(
    ("question", "searched"),
    [
        (f"In '{_TITLE}', which gauge is used?", "which gauge is used?"),
        (f"Under '{_TITLE}', which gauge is used?", "which gauge is used?"),
        (f'Which gauge is used in the article "{_TITLE}"?', "Which gauge is used?"),
        (f"Which gauge is used ({_TITLE})?", "Which gauge is used?"),
        (f"{_TITLE}: in the paper '{_TITLE}', which gauge is used?", "which gauge is used?"),
        (f"Read {_ADDRESS}. Which gauge is used?", "Which gauge is used?"),
        (f"On {_ADDRESS}/, which gauge is used?", "which gauge is used?"),
        (f"Which gauge is used on {_ADDRESS}?", "Which gauge is used?"),
        (f"Which gauge is used at the quay ({_ADDRESS})?", "Which gauge is used at the quay?"),
    ],
)
def test_only_the_name_of_the_page_is_taken_out(question: str, searched: str) -> None:
    assert own_question(question, _TITLE, (_ADDRESS,)) == searched


@pytest.mark.parametrize(
    "question",
    [
        # Another document, another address, or a place on this page.
        "In the paper 'Tidal Motion in Open Bays', which gauge is used?",
        "On https://docs.example.org/basins/open-bays, which gauge is used?",
        f"On {_ADDRESS}#gauges, which gauge is used?",
        # The subject of the question, not its source.
        f"Who wrote {_TITLE}?",
        f"How long is {_TITLE} in pages?",
        # Nothing else is asked.
        f"In '{_TITLE}', what is it?",
        f"Read {_ADDRESS}",
        _TITLE,
    ],
)
def test_everything_else_stays_in_the_question(question: str) -> None:
    assert own_question(question, _TITLE, (_ADDRESS,)) == question


def test_a_title_of_one_or_two_words_is_an_ordinary_word_of_the_question() -> None:
    question = "In Harbour basins, which gauge is used?"
    assert own_question(question, "Harbour basins", ()) == question


def test_a_loading_page_is_asked_the_same_question() -> None:
    document = _paper()
    plain = standing_passage(Focus(_ASKED, 30_000), document)

    named = standing_passage(Focus(f"In the paper '{_TITLE}', {_ASKED}", 30_000), document)

    assert named is not None
    assert named == plain
