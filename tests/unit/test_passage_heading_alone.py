"""A heading with nothing under it can be the best match of a question."""

from hearth.answers.passages.addresses import nearby_addresses
from hearth.answers.passages.blocks import blocks

PAGE = """# Kestrel stores

## Harbour branch

Kestrel Lanterns

14 Quay Street

## Lantern repairs

## Notes

The crew meets at noon.
"""


def test_a_chosen_heading_without_text_has_no_address_lines() -> None:
    page = blocks(PAGE, 4000)
    alone = next(i for i, block in enumerate(page) if not block.text)
    assert page[alone].path[-1].line == "## Lantern repairs"
    assert nearby_addresses(page, [alone]) == []


def test_the_address_under_a_chosen_name_is_still_found() -> None:
    page = blocks(PAGE, 4000)
    name, street = (
        next(i for i, block in enumerate(page) if block.text == text)
        for text in ("Kestrel Lanterns", "14 Quay Street")
    )
    assert nearby_addresses(page, [name]) == [(street,)]
