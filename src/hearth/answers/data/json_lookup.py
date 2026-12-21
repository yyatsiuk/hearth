"""A question that spells out one record's name picks that record: a lookup, not a list."""

from hearth.answers.data.json_cells import own_names
from hearth.answers.data.json_records import Records
from hearth.structured.fields import Question, spelled_out, written_as
from hearth.structured.json_terms import terms
from hearth.structured.shape import MAX_ROWS
from hearth.text.match_text import compatible


def picks_by_name(found: Records, q: Question, asked: frozenset[str]) -> bool:
    """Whether the question gives the whole name of one thing ("citations of <title>").

    `asked` holds the words of the question that name fields of the records. A name made
    only of those words is the field ("count" asked of cited_by_count), and a name more
    than MAX_ROWS records carry is a category (a venue); neither is a lookup. Two names in
    one question stay a list: the selection reply keeps only one of two keys, quoted or not
    (2026-12-20). One pass over the records' own names, ended as soon as it cannot be one.
    """
    names: set[str] = set()
    carriers = 0
    for item in found.items:
        if not isinstance(item, dict):
            continue
        if given := {literal for name in own_names(item) if (literal := _given(name, q, asked))}:
            names |= given
            carriers += 1
            if len(names) > 1 or carriers > MAX_ROWS:
                return False
    return carriers > 0


def _given(name: str, q: Question, asked: frozenset[str]) -> str | None:
    """The folded name when the question spells it out whole.

    A title can run past the length that bounds other values, so it has no cap. A one-word
    name must be written as the record writes it: "Total" is a record, "total" a word.
    """
    plain = compatible(name)
    literal = plain.casefold()
    # At the start of a list question "Total revenue" is an aggregation. A direct
    # lookup ("revenue of Total") and a quoted name are still unambiguous.
    if literal in {"total", "average", "minimum", "maximum"} and q.unquoted.startswith(
        literal + " "
    ):
        return None
    if (
        literal in q.unquoted  # the cheap test first: most names are nowhere in the question
        and any(char.isalpha() for char in literal)
        and not terms(literal) <= asked
        and spelled_out(literal, q, cap=None)
        and (len(literal.split()) > 1 or written_as(plain, q))
    ):
        return literal
    return None
