"""Sections that share the title a caller named: `find` reads the first and says so."""

from collections.abc import Sequence

from hearth.output.sections import Section
from hearth.text.match_text import compatible


def twins(
    document_sections: Sequence[Section], section: Section, query: str
) -> tuple[Section, ...]:
    """The other sections with the exact title the query named."""
    folded = compatible(query.strip()).casefold().lstrip("#").strip()
    if query.strip().isdecimal() or compatible(section.title).casefold() != folded:
        return ()
    return tuple(
        s
        for s in document_sections
        if s.number != section.number and compatible(s.title).casefold() == folded
    )
