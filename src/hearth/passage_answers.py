"""The answer to a page's own question, including explanations under authored headings."""

import re
from itertools import groupby

from hearth.passage_blocks import Block, Heading
from hearth.passage_budget import Budget, opening
from hearth.passage_ranking import rank
from hearth.search.words import tokens

_ANSWER = {"accepted answer": 0, "top answer": 1, "answer": 2}
_ATTRIBUTION = re.compile(r"^\*\*[^\n]+\*\* · score (?:-?\d+|unavailable) · [^\n]+$")


def answer_to_question(
    page: tuple[Block, ...], question: str, named: tuple[Block, ...], room: int
) -> tuple[Block, ...]:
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
            # Authored headings can be at the same level as the answer label. A second
            # scored response or the start of the comment thread ends this answer.
            start = page.index(group[0]) + 1
            end = start
            while end < len(page):
                block = page[end]
                if any(h in labels and h != heading for h in block.path):
                    break
                first = block.text.partition("\n")[0]
                if _ATTRIBUTION.fullmatch(first.removeprefix("- ")):
                    break
                end += 1
            group = page[start:end]
        if group:
            return _explanation(group, question, room)
    return ()


def _explanation(group: tuple[Block, ...], question: str, room: int) -> tuple[Block, ...]:
    """Quote the author's opening, then the passage explaining the subject it introduces."""
    sections = groupby(group, key=lambda b: b.path)
    _, intro = next(sections)
    first = opening(tuple(intro), min(room, 1400))
    if not first:
        return ()
    budget = Budget(group, room)
    budget.add(*range(len(first)))
    subject = {word for b in first for word in tokens(b.text)}
    asked = set(tokens(question))
    for path, blocks in sections:
        section = tuple(blocks)
        if not path:
            continue
        title = path[-1].title
        # An explanation headed by the term the opener just introduced can use none
        # of the question's words. Quote its strongest paragraph on that subject.
        heading_words = set(tokens(title))
        if heading_words and heading_words <= subject:
            ranked, _ = rank(section, title, room, {})
            if ranked:
                start = group.index(section[0])
                if budget.add(*(start + i for i in ranked[0].unit.indices)):
                    subject -= heading_words
            continue
        # The next part can apply the explanation to the concrete question. Keep the
        # opening example and its explanation together when they name the asked subject.
        lead = opening(section, min(room, 1000))
        if lead and any(asked.intersection(tokens(b.text)) for b in lead):
            start = group.index(lead[0])
            budget.add(*range(start, start + len(lead)))
            break
    return tuple(group[i] for i in budget.chosen)
