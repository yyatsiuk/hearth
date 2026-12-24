"""The rows of an unaligned PDF table whose heading or note is the best match."""

import re

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.ranking import Candidate

_TABLE_TITLE = re.compile(r"(?:Table|Exhibit|Schedule)\s+[A-Z]?\d", re.I)


def rows_under_note(
    page: tuple[Block, ...], best: Candidate, limit: int
) -> tuple[tuple[int, ...], ...]:
    """The best match with the rows of the table it introduces, as one group.

    A heading and a note under it hold the question's words ("applications by course"); the
    rows hold only names and numbers, so the reply showed the note and skipped the table it
    describes (recorded agent runs, 2026-12-23).
    """
    first = page[best.unit.indices[0]]
    if first.kind != "prose" or not first.path:
        return ()
    title = first.path[-1]
    if not _TABLE_TITLE.match(title.title):
        return ()  # any other heading may cover a chapter, not one table
    under = [i for i, block in enumerate(page) if title in block.path]
    rows = [i for i in under if page[i].kind == "row"]
    if not rows:
        return ()
    notes = [i for i in best.unit.indices if title in page[i].path]
    start, end = min(rows[0], *notes), max(rows[-1], *notes)
    group = tuple(i for i in under if start <= i <= end)
    # Half the reply at most: the other matches keep their room.
    return (group,) if sum(len(page[i].text) + 2 for i in group) <= limit // 2 else ()
