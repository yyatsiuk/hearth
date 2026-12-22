"""A query that names a date or a year by a noun asks for one, as "when" does."""

import pytest

from hearth.answers.evidence.query import parse
from hearth.answers.passages.select import select
from hearth.answers.passages.wanted import date_pattern

_FILLER = "Gulls sit on the breakwater while the tide turns and the ferries wait. " * 12
_DISCUSSED = (
    "Harbor clerks still argue about the first crew lift of the quay winch, and the "
    "crew calls every lift since then a copy of the first."
)
_SURVEY = "The crew surveyed the winch before the lift and the first cable was replaced."
_DATED = "That lift took place on 3 May 1961, when a deckhand was raised from a launch."


def _page(*paragraphs: str) -> str:
    return "# Quay winch\n\n" + "\n\n".join((*paragraphs, _FILLER))


@pytest.mark.parametrize(
    "query",
    ["quay winch first crew lift date", "date of the first crew lift of the quay winch"],
)
def test_a_noun_asking_for_a_date_prefers_the_dated_passage(query: str) -> None:
    page = _page(_DISCUSSED, _SURVEY, _FILLER, _DATED)

    assert "3 May 1961" in select(page, query, 420).text


def test_a_founding_year_prefers_the_passage_with_a_year() -> None:
    story = (
        "## Story\n\nThe winch yard was founded by boatmen who argued at every meeting that a "
        "yard so founded would outlast the harbor, the slip and the winch itself."
    )
    doubt = "## Doubts\n\nNobody agrees on who founded the winch yard or why."
    dated = "## Ledger\n\nThree families opened the winch yard in 1907."
    page = _page(story, _FILLER, doubt, _FILLER, dated)

    assert "1907" in select(page, "winch yard founded year", 300).text


@pytest.mark.parametrize(
    "query",
    [
        "harbor lift date",
        "date of the first harbor lift",
        "harbor lift founded year; crew size",
        "year of the harbor refit",
        "harbor yard year founded",
    ],
)
def test_nouns_that_ask_for_a_date_or_year(query: str) -> None:
    assert date_pattern(query) is not None


@pytest.mark.parametrize(
    "query",
    [
        "harbor sales by year",
        "harbor revenue fiscal year",
        "lifts per year",
        "lift of the year",
        "date format options",
        "harbor log up to date",
        "sort boats by date",
        "3 year warranty",
        "which file sets the winch speed",
    ],
)
def test_nouns_that_ask_for_no_date(query: str) -> None:
    assert date_pattern(query) is None


def test_evidence_reads_the_noun_the_same_way() -> None:
    assert parse("quay winch first crew lift date").date
    assert not parse("quay winch log up to date").date
