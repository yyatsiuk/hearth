"""The opening of the section or answer identified by the question."""

import re
from difflib import SequenceMatcher

from hearth.answers.evidence.value_blocks import requested_fields
from hearth.answers.passages.blocks import Block, Heading
from hearth.answers.passages.budget import opening
from hearth.answers.passages.named_section import named_section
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


def _same_question(title: str, query: str) -> bool:
    """Most content words must occur in the same order on both sides."""
    original, asked = tokens(title), tokens(query)
    if not title.rstrip().endswith("?") or not asked or not original:
        return False
    # Query tokens omit question words. A question about when can use all the
    # same nouns as the page's question about why.
    cues = {"why", "when", "who", "where", "what", "which", "how"}
    first = title.split(maxsplit=1)[0].casefold()
    other = query.split(maxsplit=1)[0].casefold()
    if first in cues and other in cues and first != other:
        return False
    # Removing a negation reverses a question even when most of its words match.
    negative = r"\b(?:no|never|not|without)\b|n['\u2019]t\b"
    if bool(re.search(negative, title, re.I)) != bool(re.search(negative, query, re.I)):
        return False
    # A word introduced by the caller can ask about a different property of
    # the same subject. A bare verb may be written as a gerund in the title.
    asked_terms = set(asked)
    original = [
        w[:-3] if len(w) >= 7 and w.endswith("ing") and w[:-3] in asked_terms else w
        for w in original
    ]
    # Ordered overlap distinguishes a rephrasing from a short side question about
    # the same objects. Every subject or property requested must occur in the title.
    return (
        asked_terms.issubset(original)
        and SequenceMatcher(None, original, asked, autojunk=False).ratio() >= 0.75
    )


def accepted_reply(page: tuple[Block, ...], query: str) -> tuple[int, ...]:
    """An attributed accepted response ends at another writer, even across sibling headings."""
    if not page or not page[0].path or not _ATTRIBUTION.fullmatch(page[0].text):
        return ()
    if not _same_question(page[0].path[0].title, query):
        return ()
    start = None
    for i, block in enumerate(page):
        label = block.path[-1].title.casefold() if block.path else ""
        author = _ATTRIBUTION.fullmatch(block.text)
        if start is None:
            if author and label == "accepted answer":
                start = i
            elif i and author and label.endswith("?"):
                return ()  # A separate attributed question starts another discussion.
            continue
        # Comments are attributed list items. Heading levels in an author's own
        # prose are independent of that attribution and never end the response.
        first_line = block.text.partition("\n")[0]
        if author or (first_line.startswith("- ") and _ATTRIBUTION.fullmatch(first_line[2:])):
            return tuple(range(start, i))
    return tuple(range(start, len(page))) if start is not None else ()
