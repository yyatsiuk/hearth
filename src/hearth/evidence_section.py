"""The opening of the section or answer identified by the question."""

from hearth.evidence_value_blocks import requested_fields
from hearth.passage_answers import answer_to_question
from hearth.passage_blocks import Block
from hearth.passage_budget import opening
from hearth.passage_named_section import named_section


def section_quote(
    page: tuple[Block, ...], question: str, room: int, *, exact: bool = False, field_room: int = 0
) -> tuple[Block, ...]:
    """Prefer the named section, or an answer to the page's own question."""
    if values := requested_fields(page, question, field_room):
        return values
    named = named_section(page, question, room, exact=exact)
    return opening(
        named if exact else (answer_to_question(page, question, named, room) or named), room
    )
