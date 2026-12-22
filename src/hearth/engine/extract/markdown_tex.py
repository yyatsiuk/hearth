"""Raw TeX in page text: `\\(..\\)`, `\\[..\\]`, `$$..$$`, `\\begin{..}` and clear `$..$`.

A page that leaves its formulas unrendered writes them as text. The Markdown writer escapes
backslashes and underscores in text, so `\\(x_1^2\\)` came out as `\\\\(x\\_1^2\\\\)`. Here each
formula becomes the node that rendered math already is (`data-tex`), so it is written as
`$x_1^2$` or a `$$` block with the inside untouched. Pure functions over content values.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from hearth.engine.content import ContentNode, Inline
from hearth.engine.extract.markdown_math import is_math_node
from hearth.engine.extract.markdown_scripts import ScriptDelimiter

# Where a formula is not read: code, and what is already math or not shown.
_SKIP = frozenset(
    {"pre", "code", "kbd", "samp", "tt", "textarea", "script", "style", "math", "svg"}
)
# Inline wrappers a formula can run through: Markdown turns `a_b ... c_d` into <em> pairs.
_JOIN = frozenset({"em", "i", "b", "strong", "u", "small", "span", "font", "mark"})
_ENVIRONMENTS = (
    "equation|equation\\*|displaymath|align|align\\*|alignat|alignat\\*|flalign|flalign\\*"
    "|gather|gather\\*|multline|multline\\*|eqnarray|eqnarray\\*|math"
)
_OPEN = re.compile(rf"(?<!\\)(\\\(|\\\[|\$\$|\$|\\begin\{{({_ENVIRONMENTS})\}})")
_CLOSE_PAREN = re.compile(r"(?<!\\)\\\)")
_CLOSE_BRACKET = re.compile(r"(?<!\\)\\\]")
_CLOSE_DOLLARS = re.compile(r"(?<!\\)\$\$")
_DOLLAR = re.compile(r"(?<!\\)\$")
# A stray delimiter must not swallow a page; a displayed equation is far shorter than this.
_MAX_FORMULA = 6000
_MAX_INLINE_DOLLARS = 400
_COMMAND = re.compile(r"\\[A-Za-z]+")
_SCRIPT = re.compile(r"[_^]\s*[{A-Za-z0-9]|[}A-Za-z0-9][_^]")
_PROSE_WORD = re.compile(r"(?<![\\\w])[^\W\d_]{2,}(?!\w)")
# Environments that only say "display": `$$` already does, and KaTeX has no `equation`.
_WRAPPERS = frozenset({"equation", "equation*", "displaymath", "math"})


@dataclass(frozen=True, slots=True)
class _Formula:
    start: int
    end: int
    source: str
    display: bool


def _clearly_tex(inside: str) -> bool:
    # A single $..$ is a price until the inside shows TeX: "$5 and $7_a" stays text.
    return bool(_COMMAND.search(inside) or _SCRIPT.search(inside))


def _prose(inside: str) -> bool:
    # `$$ cheap and cheerful $$` is a price-level badge or an aside, not an equation.
    return not re.search(r"[\\^_{}=]", inside) and len(_PROSE_WORD.findall(inside)) >= 2


def _display_source(source: str) -> str:
    lines = (line.strip() for line in source.splitlines())
    return "\n".join(line for line in lines if line)


def _close(text: str, start: int, pattern: re.Pattern[str]) -> re.Match[str] | None:
    found = pattern.search(text, start, start + _MAX_FORMULA)
    return found


def _dollars(text: str, opener: re.Match[str]) -> _Formula | None:
    start = opener.end()
    follower = text[start : start + 1]
    if not follower or follower.isspace():
        return None
    closer = _DOLLAR.search(text, start, start + _MAX_INLINE_DOLLARS)
    if closer is None:
        return None
    inside = text[start : closer.start()]
    # A closing dollar after a space is a price's opener ("$5 and $7"), unless the space is
    # TeX's own: `$\therefore\ $`.
    spaced = text[closer.start() - 1].isspace() and not re.search(r"\\\s$", inside)
    if spaced or text[closer.end() :][:1].isdigit() or not _clearly_tex(inside):
        return None
    source = " ".join(inside.split())
    return _Formula(
        opener.start(), closer.end(), source + (" " if inside[-1:].isspace() else ""), display=False
    )


def _double_dollars(text: str, opener: re.Match[str]) -> _Formula | None:
    # `$$$` is a price level, never an opener.
    if text[opener.start() - 1 : opener.start()] == "$" or text[opener.end() :][:1] == "$":
        return None
    closer = _close(text, opener.end(), _CLOSE_DOLLARS)
    if closer is None or text[closer.end() :][:1] == "$":
        return None
    inside = text[opener.end() : closer.start()]
    if not inside.strip() or _prose(inside):
        return None
    return _Formula(opener.start(), closer.end(), _display_source(inside), display=True)


def _environment(text: str, opener: re.Match[str]) -> _Formula | None:
    name = opener[2]
    closer = _close(text, opener.end(), re.compile(rf"\\end\{{{re.escape(name)}\}}"))
    if closer is None:
        return None
    inside = text[opener.end() : closer.start()]
    if not inside.strip():
        return None
    whole = inside if name in _WRAPPERS else text[opener.start() : closer.end()]
    return _Formula(opener.start(), closer.end(), _display_source(whole), display=True)


def _delimited(text: str, opener: re.Match[str]) -> _Formula | None:
    kind = opener[1]
    if kind == "$":
        return _dollars(text, opener)
    if kind == "$$":
        return _double_dollars(text, opener)
    if kind.startswith("\\begin"):
        return _environment(text, opener)
    closer = _close(text, opener.end(), _CLOSE_PAREN if kind == "\\(" else _CLOSE_BRACKET)
    inside = text[opener.end() : closer.start()] if closer else ""
    if closer is None or not inside.strip():
        return None
    inline = kind == "\\("
    # `\[0-9\]+` is a regular expression written in prose, not an equation.
    if re.fullmatch(r"[\w\-\\^.,]*", inside) and text[closer.end() :][:1] in {"+", "*", "?", "{"}:
        return None
    source = " ".join(inside.split()) if inline else _display_source(inside)
    return _Formula(opener.start(), closer.end(), source, display=not inline)


def find_formulas(text: str) -> list[_Formula]:
    """The formulas written with explicit delimiters, left to right, never overlapping."""
    found: list[_Formula] = []
    position = 0
    while opener := _OPEN.search(text, position):
        formula = _delimited(text, opener)
        if formula is None:
            position = opener.end()
            continue
        found.append(formula)
        position = formula.end
    return found


@dataclass(frozen=True, slots=True)
class _Segment:
    """One child of a run, with the text it contributes to the run's formula search."""

    child: ContentNode
    text: str
    start: int
    inline_text: bool


def _flat(node: ContentNode) -> str | None:
    """The text of a plain inline subtree, or None when it holds anything else."""
    if node.tag == "#text":
        return None if isinstance(node, ScriptDelimiter) else node.text
    if node.tag == "br":
        return "\n"
    if node.tag not in _JOIN:
        return None
    parts = [_flat(child) for child in node.children]
    if any(part is None for part in parts):
        return None
    inner = "".join(part for part in parts if part is not None)
    # Markdown makes <em> of `_..._`; inside a formula that was a subscript marker.
    return f"_{inner}_" if node.tag in {"em", "i"} and inner else inner


def _runs(children: tuple[ContentNode, ...]) -> Iterator[list[_Segment] | ContentNode]:
    run: list[_Segment] = []
    offset = 0
    for child in children:
        text = _flat(child)
        if text is None:
            if run:
                yield run
                run, offset = [], 0
            yield child
            continue
        run.append(_Segment(child, text, offset, child.tag == "#text"))
        offset += len(text)
    if run:
        yield run


def _formula_node(formula: _Formula) -> ContentNode:
    attrs = {"data-tex": formula.source}
    if formula.display:
        attrs["display"] = "block"
    return Inline("span", attrs=attrs)


def _usable(formula: _Formula, run: list[_Segment]) -> bool:
    """A formula whose ends cut through a wrapper, or lie wholly inside one, is left to it."""
    first = next(s for s in reversed(run) if s.start <= formula.start)
    last = next(s for s in reversed(run) if s.start < formula.end)
    if first is last:
        return first.inline_text
    cut_start = first.start < formula.start and not first.inline_text
    cut_end = last.start + len(last.text) > formula.end and not last.inline_text
    return not (cut_start or cut_end)


def _slice(run: list[_Segment], start: int, end: int) -> list[ContentNode]:
    """The children covering run text [start, end); a text node is cut, a wrapper is whole."""
    out: list[ContentNode] = []
    for segment in run:
        low, high = segment.start, segment.start + len(segment.text)
        if high <= start or low >= end or (low == high and not start <= low < end):
            continue
        if segment.inline_text and (low < start or high > end):
            piece = segment.text[max(start, low) - low : min(end, high) - low]
            if piece:
                out.append(Inline("#text", piece))
        else:
            out.append(segment.child)
    return out


def _rewrite_run(run: list[_Segment]) -> list[ContentNode] | None:
    text = "".join(s.text for s in run)
    formulas = [f for f in find_formulas(text) if _usable(f, run)]
    if not formulas:
        return None
    out: list[ContentNode] = []
    position = 0
    for formula in formulas:
        out.extend(_slice(run, position, formula.start))
        out.append(_formula_node(formula))
        position = formula.end
    out.extend(_slice(run, position, len(text)))
    return out


def _holders(root: ContentNode) -> set[int]:
    """The ids of the nodes with "$" or a backslash in their own text or below it.

    Every opening delimiter (`_OPEN`) has one of the two, so no other node can hold a formula.
    The ids stay valid while `root` is alive, which is as long as `_mark` asks about them.
    """
    order = [root]
    for node in order:  # grows while it is read: level by level
        order.extend(node.children)
    found: set[int] = set()
    for node in reversed(order):
        text = node.text
        if "$" in text or "\\" in text or not found.isdisjoint(map(id, node.children)):
            found.add(id(node))
    return found


def _mark(node: ContentNode, holders: set[int]) -> ContentNode:
    if not node.children or id(node) not in holders or node.tag in _SKIP or is_math_node(node):
        return node
    rebuilt: list[ContentNode] = []
    changed = False
    for part in _runs(node.children):
        if isinstance(part, ContentNode):
            rebuilt.append(part)
            continue
        rewritten = _rewrite_run(part)
        changed = changed or rewritten is not None
        rebuilt.extend(rewritten if rewritten is not None else (s.child for s in part))
    children = tuple(_mark(child, holders) for child in rebuilt)
    if not changed and all(new is old for new, old in zip(children, node.children, strict=True)):
        return node
    return replace(node, children=children)


def mark_tex(root: ContentNode) -> ContentNode:
    """`root` with each formula written in page text as a math node; code is untouched."""
    return _mark(root, _holders(root))
