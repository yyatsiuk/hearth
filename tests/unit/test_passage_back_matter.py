"""Reference and link sections are read when asked for, not to fill the room left over."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.passages.select import select
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

_FILLER = "Gulls sit on the breakwater while the tide turns and the ferries wait. " * 12
_BODY = (
    "# Quay winch\n\nThe quay winch lifts small boats out of the harbor for repair.\n\n"
    f"## Weather\n\n{_FILLER}\n\n"
    "## Crew lifts\n\nA deckhand was the first person the winch carried ashore.\n\n"
)
_SEE_ALSO = (
    "## See also\n\n- [Quay winch museum](https://example.test/museum)\n"
    "- [Quay winch society](https://example.test/society)\n\n"
)
_LINKS = (
    "## External links\n\nThe archive has media about the [quay winch](https://example.test/a).\n\n"
    "- [Quay winch photographs](https://example.test/photos)\n"
    "- [Quay winch operating manual](https://example.test/manual)\n"
)
_PAGE = _BODY + _SEE_ALSO + _LINKS
_ROOM = 600


def test_link_sections_do_not_fill_the_room_left() -> None:
    text = select(_PAGE, "quay winch first person carried", _ROOM).text

    assert "A deckhand was the first person" in text
    for listed in ("museum", "society", "photographs", "operating manual", "archive has media"):
        assert listed not in text


def test_reference_entries_do_not_fill_the_room_left() -> None:
    references = (
        "## References\n\n1. [↑](https://example.test/a#cite_ref-1) Quay winch annual, p. 4.\n\n"
        "2. [↑](https://example.test/a#cite_ref-2) Quay winch yearbook, p. 9.\n"
    )
    notes = "## Notes\n\n- [^](https://example.test/a#cite_ref-3) Quay winch gazette.\n"

    text = select(_BODY + notes + references, "quay winch first person carried", _ROOM).text

    assert "A deckhand" in text
    assert "annual" not in text and "yearbook" not in text and "gazette" not in text


def test_a_question_that_asks_for_links_gets_them() -> None:
    text = select(_PAGE, "quay winch external links", _ROOM).text

    assert "operating manual" in text


def test_a_word_only_the_link_section_holds_is_still_shown() -> None:
    text = select(_PAGE, "quay winch photographs", _ROOM).text

    assert "Quay winch photographs" in text


def test_link_sections_answer_when_nothing_else_matches() -> None:
    text = select(_PAGE, "photographs museum", _ROOM).text

    assert "photographs" in text and "museum" in text


def test_prose_notes_are_ordinary_text() -> None:
    notes = "## Notes\n\nThe quay winch first carried a person in calm water.\n"

    text = select(_BODY + notes, "quay winch first person carried", _ROOM).text

    assert "calm water" in text


@pytest.mark.parametrize("named", [False, True], ids=["search", "url"])
def test_evidence_quotes_the_text_and_not_the_link_sections(named: bool) -> None:
    url = "https://docs.example.com/winch"
    question = "quay winch first person carried"
    response = SearchResponse(query=question, results=(SearchResult(title="Quay winch", url=url),))

    reply = render(response, [page(url, text=_PAGE)], question, 1_200, named=named)

    assert "A deckhand was the first person" in reply
    for listed in ("museum", "society", "photographs", "operating manual"):
        assert listed not in reply
