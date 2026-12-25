"""Text a question quotes and the page prints is shown, also beside a named section."""

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.named_section import named_section
from hearth.answers.passages.quoted import _quotations, quoted_groups
from hearth.answers.passages.select import select

_FILLER = "Gulls sit on the breakwater while the tide turns and the ferries wait. " * 6


def _notes(subject: str, count: int = 12) -> str:
    return "".join(f"## {subject} {n}\n\n{_FILLER}\n\n" for n in range(count))


_FIRST = "```\nawait flush_if_needed()\nawait drain_quietly()\n```"
_NAMED = "Await the return block, beginning exactly when the gauge asks."
_PUMPS = (
    f"# Yard manual\n\n{_notes('Quay')}## Pump controls\n\n"
    f"### `async yard.pumps.flush()`\n\nDoes the same as these two calls:\n\n{_FIRST}\n\n"
    f"### `async yard.pumps.flush_if_needed()`\n\n{_NAMED}\n"
)


def test_quoted_code_beside_the_named_section_is_shown() -> None:
    query = "return the block beginning 'await flush_if_needed(' exactly"
    assert named_section(blocks(_PUMPS, 1500), query, 1500)

    text = select(_PUMPS, query, 1500).text

    assert _FIRST in text
    assert _NAMED in text


_HAUL = "```\nlift(crates)\ndef haul(n): ...\n```"
_CRANES = (
    "# Yard manual\n\n"
    + "".join(
        f"## Haul {n}\n\nReturn the block: def haul and lift the crates beginning exactly here.\n\n"
        for n in range(30)
    )
    + f"## Hoists\n\nFor example:\n\n{_HAUL}\n"
)


@pytest.mark.parametrize(
    "quoted",
    [
        "'lift(crates)\\ndef haul(n)'",
        "`lift(crates)\\ndef haul(n)`",
        '"lift(crates)\\ndef haul(n)"',
        "'lift(crates)   def\\u0020haul(n)\\uf0c1'",
    ],
)
def test_quoted_code_is_found_whatever_its_escapes(quoted: str) -> None:
    text = select(_CRANES, f"return the block beginning {quoted} exactly", 1500).text

    assert _HAUL in text


@pytest.mark.parametrize(
    ("query", "quotations"),
    [
        ("the crane's haul(n)'s lift, as the winch's manual says", ()),
        (
            "'harbour' or 'low tide table' under 'the old winch'",
            ("low tide table", "the old winch"),
        ),
        ("he said \u201cslack the line\u201d and `slack  the line`", ("slack the line",)),
        ("\u201edie alte Winde\u201c", ("die alte Winde",)),
        ("\u00able vieux treuil\u00bb", ("le vieux treuil",)),
    ],
)
def test_apostrophes_and_short_words_are_not_quotations(
    query: str, quotations: tuple[str, ...]
) -> None:
    assert _quotations(query) == quotations


def test_a_quotation_the_page_prints_all_over_points_nowhere() -> None:
    page = blocks(_CRANES, 1500)

    assert quoted_groups(page, "'the crates beginning'") == ()
    assert len(quoted_groups(page, "'For example:'")) == 1


def test_a_named_section_without_the_quotation_is_followed_by_the_next_best_passages() -> None:
    elsewhere = "A gauge that reads low means flush_if_needed() has nothing to do."
    page = _PUMPS.replace("## Quay 3\n\n", f"## Quay 3\n\n{elsewhere}\n\n")

    text = select(page, "return the block beginning 'await flush_if_needed(' exactly", 1500).text

    assert _NAMED in text
    assert elsewhere in text
