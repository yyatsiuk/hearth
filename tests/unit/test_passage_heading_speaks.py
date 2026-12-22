"""A heading that names what was asked speaks for a paragraph that never repeats its words."""

import pytest

from hearth.answers.passages.select import select

_MENTIONS = (
    "Clerks say the yard was founded on a wager between two families of the harbor.",
    "The foundation of the quay wall was repaired after the storm of the long winter.",
)
_ANSWER = "In 1907 three boatmen opened a workshop beside the old slip and hired a deckhand."
_FILLER = "Gulls sit on the breakwater while the tide turns and the ferries wait. " * 12


def _page(heading: str) -> str:
    mentions = "\n\n".join(f"## Note {n}\n\n{text}" for n, text in enumerate(_MENTIONS))
    return f"# Quay winch\n\n{mentions}\n\n## {heading}\n\n{_ANSWER}\n\n## Tides\n\n{_FILLER}\n"


@pytest.mark.parametrize("room", [240, 420])
def test_a_section_headed_by_the_asked_words_is_read(room: int) -> None:
    page = _page("Civic charter and first council of the town")

    assert _ANSWER in select(page, "established year civic charter", room).text


def test_one_asked_word_in_a_heading_does_not_speak_for_its_text() -> None:
    page = _page("Official notices and charges of the town")

    assert _ANSWER not in select(page, "established year civic charter", 240).text
