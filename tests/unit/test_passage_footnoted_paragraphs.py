"""A paragraph that ends on a footnote mark is finished, not a printed line to be continued."""

import pytest

from hearth.answers.passages.select import select

_NOTE = "[\\[{}\\]](https://example.test/wiki/Quay_(harbor)#cite_note-{})"
_SUMMARY = (
    "The quay winch was the first machine that carried a person across the harbor, and the "
    "winch crew, the harbor clerks and the pilots of the quay all wrote about what the winch "
    "carried and which person rode it first in the long record of the harbor."
)
_LOSS = (
    "A storm broke the cable and the crew wrote a long account of the lost buoy, the flooded "
    "shed and the repairs that the harbor paid for during that whole winter and the spring."
)
_DATED = (
    "A deckhand was the first person carried ashore, which happened beside the old slip while "
    "the whole crew watched from the quay and the tide was still coming in from the west."
)
_FILLER = "Gulls sit on the breakwater while the tide turns and the ferries wait. " * 12


@pytest.mark.parametrize("marks", [(3,), (3, 4)], ids=["one mark", "two marks"])
def test_a_footnoted_paragraph_is_not_joined_to_the_next(marks: tuple[int, ...]) -> None:
    notes = "".join(_NOTE.format(n, n) for n in marks)
    body = "\n\n".join(f"{text}{notes}" for text in (_LOSS, _DATED))
    sections = (("Summary", _SUMMARY), ("History", body), ("Tides", _FILLER))
    page = "\n\n".join(["# Quay winch", *(f"## {name}\n\n{text}" for name, text in sections)])

    text = select(page, "quay winch first person carried", 700).text

    assert "deckhand was the first person" in text
