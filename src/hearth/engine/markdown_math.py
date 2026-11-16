"""TeX from math markup, and LaTeXML's equation tables as display math blocks."""

import re
from collections.abc import Iterator

from hearth.engine.content import ContentNode, plain

# LaTeXML lays out numbered and aligned equations as tables (ar5iv, arXiv HTML editions).
_EQUATION_TABLES = frozenset({"ltx_eqn_table", "ltx_equation", "ltx_equationgroup"})
_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)*")


def _walk(node: ContentNode) -> Iterator[ContentNode]:
    yield node
    for child in node.children:
        yield from _walk(child)


def tex(node: ContentNode) -> str | None:
    for child in _walk(node):
        if child.tag == "annotation" and "tex" in child.attrs.get("encoding", ""):
            return plain(child)
    return node.attrs.get("data-tex") or node.attrs.get("alttext")


def inline_math(source: str) -> str:
    # Papers set plain numbers as math ($3.5$ days on $8$ GPUs); as text they read and
    # match like the prose around them (pdf-arxiv-attention, math-ar5iv-attention).
    value = source.strip()
    return value if _NUMBER.fullmatch(value) else f"${source}$"


def is_equation_table(node: ContentNode) -> bool:
    return node.tag == "table" and not _EQUATION_TABLES.isdisjoint(
        node.attrs.get("class", "").split()
    )


def _cell_tex(cell: ContentNode) -> str:
    maths = [tex(n) for n in _walk(cell) if n.tag == "math"]
    if any(maths):
        return " ".join(m for m in maths if m)
    text = " ".join(plain(cell).split())
    return f"\\text{{{text}}}" if text else ""


def _row_block(row: ContentNode) -> str:
    cells = [c for c in row.children if c.tag in {"td", "th"}]
    numbers = [c for c in cells if "ltx_eqn_eqno" in c.attrs.get("class", "").split()]
    parts = [part for c in cells if c not in numbers for part in [_cell_tex(c)] if part]
    if not parts:
        return ""
    label = " ".join(plain(numbers[0]).split()).strip("()") if numbers else ""
    tag = f" \\tag{{{label}}}" if label else ""
    return f"$$\n{' '.join(parts)}{tag}\n$$"


def equation_blocks(node: ContentNode) -> str | None:
    """One display block per equation row, with its number as a TeX tag; never a GFM table."""
    blocks = [
        block for row in _walk(node) if row.tag == "tr" for block in [_row_block(row)] if block
    ]
    return "\n\n" + "\n\n".join(blocks) + "\n\n" if blocks else None
