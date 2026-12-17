"""TeX from math markup, and LaTeXML's equation tables as display math blocks."""

import re
from collections.abc import Callable, Iterator

from hearth.engine.content import ContentNode, plain
from hearth.engine.extract.mathml_tex import mathml_tex

# LaTeXML lays out numbered and aligned equations as tables (ar5iv, arXiv HTML editions).
_EQUATION_TABLES = frozenset({"ltx_eqn_table", "ltx_equation", "ltx_equationgroup"})
_TEX_ENCODINGS = frozenset(
    {"application/x-tex", "application/x-latex", "text/tex", "text/latex", "tex", "latex"}
)
_NUMBER = re.compile(r"-?\d+(?:[.,]\d+)*")


def _walk(node: ContentNode) -> Iterator[ContentNode]:
    yield node
    for child in node.children:
        yield from _walk(child)


def is_math_node(node: ContentNode) -> bool:
    return (
        node.tag in {"math", "mjx-container"}
        or "data-tex" in node.attrs
        or "katex" in node.attrs.get("class", "").split()
    )


def author_tex(node: ContentNode) -> str | None:
    """The TeX a page's author wrote for this math, if there is any."""
    for child in _walk(node):
        if (
            child.tag == "annotation"
            and child.attrs.get("encoding", "").lower() in _TEX_ENCODINGS
            and (source := plain(child)).strip()
        ):
            return source
    return node.attrs.get("data-tex") or node.attrs.get("alttext")


def tex(node: ContentNode) -> str | None:
    if (source := author_tex(node)) is not None:
        return source
    # MathML with no TeX of its own (also inside a MathJax or KaTeX shell): write it as TeX,
    # or leave the whole formula to the plain reading.
    return next((t for n in _walk(node) if n.tag == "math" and (t := mathml_tex(n))), None)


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


def _untranslated_script(node: ContentNode) -> bool:
    # A presentation-only script has no TeX for the display block. Render the row as inline
    # math and text so an authored equation in the same cell cannot hide the missing operand.
    if is_math_node(node) and author_tex(node) is not None:
        return False
    return node.tag in {"sub", "sup", "msub", "msup", "msubsup"} or any(
        _untranslated_script(c) for c in node.children
    )


def _row_block(row: ContentNode, render: Callable[[ContentNode], str]) -> str:
    cells = [c for c in row.children if c.tag in {"td", "th"}]
    if any(_untranslated_script(cell) for cell in cells):
        return " ".join(part for cell in cells if (part := render(cell).strip()))
    numbers = [c for c in cells if "ltx_eqn_eqno" in c.attrs.get("class", "").split()]
    parts = [part for c in cells if c not in numbers for part in [_cell_tex(c)] if part]
    if not parts:
        return ""
    label = " ".join(plain(numbers[0]).split()).strip("()") if numbers else ""
    tag = f" \\tag{{{label}}}" if label else ""
    return f"$$\n{' '.join(parts)}{tag}\n$$"


def equation_blocks(node: ContentNode, render: Callable[[ContentNode], str]) -> str | None:
    """One display block per equation row, with its number as a TeX tag; never a GFM table."""
    blocks = [
        block
        for row in _walk(node)
        if row.tag == "tr"
        for block in [_row_block(row, render)]
        if block
    ]
    return "\n\n" + "\n\n".join(blocks) + "\n\n" if blocks else None
