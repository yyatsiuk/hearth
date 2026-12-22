"""Which of a table's rows the blocks of a reply already show."""

import re
from collections.abc import Sequence

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.table_blocks import Table
from hearth.text.markdown_cells import cells

RULE = re.compile(r":?-+:?")


def table_span(table: Table) -> tuple[int, int]:
    first = table.caption_start or table.block
    return first.start, table.block.start + len(table.block.text)


def shown_blocks(table: Table, visible: Sequence[Block]) -> list[Block]:
    low, high = table_span(table)
    return [b for b in visible if low <= b.start < high]


def _printed_rows(inside: Sequence[Block]) -> int:
    """The table lines the blocks print, not counting a header printed above the rows."""
    total = 0
    for block in inside:
        lines = [line for line in block.text.splitlines() if line.startswith("|")]
        rule = next(
            (i for i, line in enumerate(lines) if all(RULE.fullmatch(c) for c in cells(line))),
            -1,
        )
        total += len(lines) - (rule + 1)
    return total


def shown_in_part(table: Table, inside: Sequence[Block]) -> bool:
    rows = len(table.block.text.splitlines()) - len(table.headers)
    return any(b.omitted_records for b in inside) or _printed_rows(inside) < rows
