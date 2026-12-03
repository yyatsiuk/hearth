"""Every day a question names gets a passage before a second one for any of them.

seattlerefined.com's weekend guide answered "Saturday Nov. 28 Sunday Nov. 29 free
admission" with the Saturday section and skipped the Sunday one, whose event shares no
word with the question but the day in its heading (2026-11-26). When the question names
two or more days and each is a section's heading, the opening of each section is kept.
"""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block, Heading, is_list_item
from hearth.text.match_text import compatible

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY = re.compile(
    r"\b(mon|tue|wed|thu|fri|sat|sun)(?:day|s|sday|nesday|rsday|urday)?\b\.?", re.I
)
_SHARE = 0.5
_OPENING_CHARS = 600


def _days(text: str) -> set[str]:
    return {m[1].lower() for m in _WEEKDAY.finditer(compatible(text))}


def _opening(page: Sequence[Block], heading: Heading) -> tuple[int, ...]:
    """The first block under the heading, and the short list items right after it."""
    first = next((i for i, b in enumerate(page) if b.text and b.path[-1:] == (heading,)), None)
    if first is None:
        return ()
    group, size = [first], len(page[first].text)
    for j in range(first + 1, len(page)):
        block = page[j]
        if block.path != page[first].path or not is_list_item(block.text):
            break
        size += len(block.text) + 2
        if size > _OPENING_CHARS:
            break
        group.append(j)
    return tuple(group)


def named_parts(page: tuple[Block, ...], query: str, limit: int) -> tuple[tuple[int, ...], ...]:
    """Groups to keep: the opening of each section headed by a day the question names."""
    asked = _days(query)
    if len(asked) < 2:
        return ()
    headed: dict[str, Heading] = {}
    for block in page:
        for heading in block.path:
            for day in _days(heading.title) & asked:
                headed.setdefault(day, heading)
    if len(headed) < 2 or len(set(headed.values())) < 2:
        return ()
    groups: list[tuple[int, ...]] = []
    room = int(limit * _SHARE)
    for day in sorted(headed, key=_DAYS.index):
        group = _opening(page, headed[day])
        size = sum(len(page[i].text) + 2 for i in group)
        if group and size <= room:
            groups.append(group)
            room -= size
    return tuple(groups)
