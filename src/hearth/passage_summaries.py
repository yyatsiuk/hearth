"""Find a self-contained answer the author already grouped as a summary or comment."""

import re
from collections.abc import Iterator, Sequence
from itertools import groupby

from hearth.passage_blocks import Block, assemble, is_list_item
from hearth.passage_literal import text_read
from hearth.passage_question_words import content_query
from hearth.search.words import tokens


def _terms(text: str) -> set[str]:
    # Hyphenated period labels ("12-month") describe the same interval as "12 months".
    return {
        w.removesuffix("s") if len(w) > 3 else w for w in tokens(text_read(text).replace("-", " "))
    }


_SUMMARY = re.compile(r"\b(?:summary|highlights|main points|key findings)\b", re.I)
_RECOMMEND = re.compile(r"\b(?:suggest(?:ed)?|recommend(?:ed|ation)?|alternative)\b", re.I)
_ADVICE = re.compile(
    r"\b(?:recommend|suggest|try using|check out|consider using|alternative is)\b", re.I
)
_AUTHOR = re.compile(r"^\s*[-*] \*\*[^*\n]+\*\* · [^\n]+")


def _recommendation(page: Sequence[Block], query: str) -> tuple[Block, ...]:
    if not _RECOMMEND.search(query):
        return ()
    # An attributed comment directly recommending something is better evidence than
    # another comment comparing the same products. Keep the writer's own paragraphs.
    asked = _terms(content_query(query)) - {
        "instead",
        "comment",
        "commenter",
        "recommended",
        "suggest",
        "alternative",
        "tool",
    }
    comments: list[tuple[int, tuple[Block, ...]]] = []
    current: list[Block] = []
    for block in page:
        if _AUTHOR.match(block.text):
            current = []
        elif not current or block.path != current[0].path or not block.text.startswith("  "):
            current = []
            continue
        current.append(block)
        if (
            len(current) <= 3
            and _ADVICE.search(block.text)
            and (hits := asked & _terms(block.text))
        ):
            comments.append((len(hits), tuple(current)))
    if not comments:
        return ()
    score, answer = max(comments, key=lambda pair: pair[0])
    # Advice about a different subject must yield to a passage naming more of the question.
    if any(len(asked & _terms(b.text)) > score for b in page):
        return ()
    return answer


def _summary_groups(page: tuple[Block, ...]) -> Iterator[tuple[Block, ...]]:
    for path, run in groupby(page, key=lambda b: b.path):
        if not path or not _SUMMARY.search(path[-1].title):
            continue
        group = tuple(run)
        # A prose release can be printed in a single plain-text fence. The opening
        # fence is its summary; subsequent sections may also be printed as fences.
        if group[0].text.startswith("```\n"):
            yield group[:1]
        elif group and is_list_item(group[0].text):
            yield tuple(b for b in group if is_list_item(b.text))


def author_summary(page: tuple[Block, ...], query: str, limit: int) -> tuple[Block, ...]:
    if answer := _recommendation(page, query):
        return answer if len(assemble(answer)[0]) <= limit else ()
    asked = _terms(content_query(query))
    if len(asked) < 3:
        return ()
    for group in _summary_groups(page):
        by_block = [(b, asked & _terms(b.text)) for b in group]
        covered: set[str] = set()
        answer_blocks = []
        for b, hits in sorted(by_block, key=lambda pair: -len(pair[1])):
            if hits - covered:
                answer_blocks.append(b)
                covered.update(hits)
        if covered == asked:
            answer = tuple(sorted(answer_blocks, key=lambda b: b.start))
            if len(assemble(answer)[0]) <= min(3000, limit):
                return answer
    return ()
