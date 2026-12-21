"""The opening of the section or answer identified by the question."""

from hearth.answers.evidence.value_blocks import requested_fields
from hearth.answers.passages.accepted import question_answer
from hearth.answers.passages.blocks import Block
from hearth.answers.passages.budget import opening
from hearth.answers.passages.named_section import named_section


def section_quote(
    page: tuple[Block, ...], question: str, room: int, *, exact: bool = False, field_room: int = 0
) -> tuple[Block, ...]:
    """Prefer the named section, or an answer to the page's own question."""
    if values := requested_fields(page, question, field_room):
        return values
    named = named_section(page, question, room, exact=exact)
    return opening(named if exact else (question_answer(page, question, named) or named), room)
