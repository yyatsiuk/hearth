"""Tables as an agent reads them: no cell padding and the shortest rule line.

A Markdown table stays a table as `|a|b|` over `|-|-|` (GitHub Flavored Markdown needs one
hyphen a column) and no cell's text changes. Only a header with a rule line of its own width
under it, and the rows after them, count as a table: a boxed diagram or a column layout in
plain text has no such rule, and its spaces carry meaning. A person at the command line gets
the reply as it was.
"""

import re
from collections.abc import Iterator, Sequence

from hearth.output.sections import fence_after_line
from hearth.tools.caller import words

# Three spaces of indent at most: four make an indented code block.
_ROW = re.compile(r" {0,3}\|.*(?<!\\)\|[ \t]*")
_RULE = re.compile(r" {0,3}\|(?:[ \t]*:?-+:?[ \t]*\|)+[ \t]*")
_BAR = re.compile(r"(?<!\\)\|")


def _cells(line: str) -> list[str]:
    return [cell.strip(" \t") for cell in _BAR.split(line.strip())[1:-1]]


def _written(line: str, *, rule: bool) -> str:
    indent = line[: len(line) - len(line.lstrip(" "))]
    # A cell that ends in a backslash keeps a space, or the backslash would escape the bar.
    cells = ("-" if rule else c + " " if c.endswith("\\") else c for c in _cells(line))
    return f"{indent}|{'|'.join(cells)}|"


def _starts(lines: Sequence[str], at: int) -> bool:
    """Whether `lines[at]` is a header: no row before it, a rule of its width after it."""
    return (
        at + 1 < len(lines)
        and _RULE.fullmatch(lines[at + 1]) is not None
        and len(_cells(lines[at])) == len(_cells(lines[at + 1]))
        and not (at and _ROW.fullmatch(lines[at - 1]))
    )


def _compacted(lines: Sequence[str]) -> Iterator[str]:
    fence: str | None = None
    rows = 0  # lines of the current table written so far
    for at, line in enumerate(lines):
        fenced = fence is not None
        fence = fence_after_line(fence, line)
        in_code = fenced or fence is not None
        if in_code or not _ROW.fullmatch(line) or not (rows or _starts(lines, at)):
            rows = 0
            yield line
            continue
        rows += 1
        yield _written(line, rule=rows == 2)


def lean_tables(text: str) -> str:
    """`text` with each Markdown table outside code written compactly."""
    return "\n".join(_compacted(text.split("\n"))) if "|" in text else text


def agent_tables(text: str) -> str:
    """`lean_tables` for a reply an agent reads."""
    return text if words("mcp", "cli") == "cli" else lean_tables(text)
