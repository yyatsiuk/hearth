"""A table as a browser's parser would build it: rows of cells, and everything else beside it.

HTML allows only rows and cells in a table. A browser moves anything else out in front of it, but
a script can build such a table as it is, and the plain HTTP reader's parser leaves it so: a form
around a row's cells is common on older sites, and hid the whole row.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field, replace

from hearth.engine.content import ContentNode
from hearth.engine.extract.list_entries import is_blank, spread

_CELLS = frozenset({"td", "th"})
_SECTIONS = frozenset({"thead", "tbody", "tfoot"})
_COLUMNS = frozenset({"caption", "colgroup", "col"})
_PARTS = _CELLS | _SECTIONS | _COLUMNS | {"tr"}


@dataclass(frozen=True, slots=True)
class SettledTable:
    """The table with only its own parts in it, and what stood outside its cells."""

    table: ContentNode
    before: tuple[ContentNode, ...]
    after: tuple[ContentNode, ...]


def _parts(node: ContentNode, parts: frozenset[str]) -> Iterator[ContentNode]:
    for child in node.children:
        yield from spread(child, parts) or (child,)


def _holding(node: ContentNode, children: list[ContentNode]) -> ContentNode:
    """`node` itself when it already holds just these children, as almost every table does."""
    same = len(children) == len(node.children) and all(
        new is old for new, old in zip(children, node.children, strict=True)
    )
    return node if same else replace(node, children=tuple(children))


@dataclass(slots=True)
class _Settling:
    """One walk over a table, gathering what stands outside its cells."""

    before: list[ContentNode] = field(default_factory=list)
    after: list[ContentNode] = field(default_factory=list)
    captioned: bool = False
    in_rows: bool = False

    def _outside(self, part: ContentNode) -> None:
        (self.after if self.in_rows else self.before).append(part)

    def row(self, node: ContentNode) -> ContentNode:
        kept: list[ContentNode] = []
        for part in _parts(node, _CELLS):
            if part.tag in _CELLS or is_blank(part):
                kept.append(part)
            else:
                self._outside(part)
        self.in_rows = True
        return _holding(node, kept)

    def section(self, node: ContentNode) -> ContentNode:
        """The table or one of its sections; cells that stand in no row make one."""
        kept: list[ContentNode] = []
        cells: list[ContentNode] = []

        def close_row() -> None:
            if cells:
                kept.append(self.row(ContentNode("tr", children=tuple(cells))))
                cells.clear()

        for part in _parts(node, _PARTS):
            if part.tag in _CELLS:
                cells.append(part)
                continue
            if is_blank(part):
                kept.append(part)
                continue
            close_row()
            if part.tag == "tr":
                kept.append(self.row(part))
            elif part.tag in _SECTIONS:
                kept.append(self.section(part))
            elif part.tag in _COLUMNS and not (part.tag == "caption" and self.captioned):
                self.captioned = self.captioned or part.tag == "caption"
                kept.append(part)
            else:
                self._outside(part)
        close_row()
        return _holding(node, kept)


def settled_table(node: ContentNode) -> SettledTable:
    walk = _Settling()
    table = walk.section(node)
    return SettledTable(table, tuple(walk.before), tuple(walk.after))
