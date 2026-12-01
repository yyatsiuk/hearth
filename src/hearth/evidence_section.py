"""The opening of the section or answer identified by the question."""

import re

from hearth.evidence_value_blocks import requested_fields
from hearth.passage_blocks import Block, Heading
from hearth.passage_budget import opening
from hearth.passage_named_section import named_section
from hearth.search.words import tokens

_ANSWER = {"accepted answer": 0, "top answer": 1, "answer": 2}
_ATTRIBUTION = re.compile(r"^\*\*[^\n]+\*\* · score (?:-?\d+|unavailable) · [^\n]+$")


def _answer(page: tuple[Block, ...], question: str, named: tuple[Block, ...]) -> tuple[Block, ...]:
    """A question page labels the accepted or top answer, or lists its answers in rank order."""
    labels: dict[Heading, int] = {}
    for block in page:
        for heading in block.path:
            priority = _ANSWER.get(heading.title.casefold())
            if priority is not None:
                labels[heading] = priority
    if not labels:
        return ()
    asked = set(tokens(question))
    for heading in sorted(labels, key=labels.__getitem__):
        group = tuple(b for b in page if heading in b.path and b.text)
        if not group:
            continue
        parents = group[0].path[: group[0].path.index(heading)]
        title = " ".join(h.title for h in parents)
        # An unrelated question can name a side topic in a later reply; keep its usual ranking.
        title_words = set(tokens(title))
        if not asked or 2 * len(asked & title_words) < len(asked):
            continue
        attributed = _ATTRIBUTION.fullmatch(group[0].text)
        # A manual can have an "Answer" command. Require a question or a scored author line.
        if labels[heading] == _ANSWER["answer"] and "?" not in title and not attributed:
            continue
        if named and not any(
            h not in parents and (words := set(tokens(h.title))) and words <= title_words
            for h in named[0].path
        ):
            # A separate named subtopic can be more specific than the page's own question.
            continue
        if attributed:
            group = group[1:]
        if group:
            return group
    return ()


def section_quote(
    page: tuple[Block, ...], question: str, room: int, *, exact: bool = False, field_room: int = 0
) -> tuple[Block, ...]:
    """Prefer the named section, or an answer to the page's own question."""
    if values := requested_fields(page, question, field_room):
        return values
    named = named_section(page, question, room, exact=exact)
    return opening(named if exact else (_answer(page, question, named) or named), room)
