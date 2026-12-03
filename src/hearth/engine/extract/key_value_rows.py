"""Read repeated label and value cells as list items, without flattening surrounding prose."""

from dataclasses import replace

from hearth.engine.extract.result_cards import CARD_ITEM, CARD_LIST
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node

_SKIP = {"a", "table", "pre", "code", "blockquote", "nav", "form"}
_INLINE = {"#text", "span", "a", "b", "strong", "i", "em", "sub", "sup", "s", "del", "small"}
_CELLS = {"div", "span", "dt", "dd"}


def _children(node: Node) -> tuple[Node, ...]:
    return tuple(n for n in node.children if n.tag != "#text" or n.text.strip())


def _inline(node: Node) -> bool:
    return node.tag in _INLINE and all(_inline(c) for c in node.children)


def _cell(node: Node) -> Node | None:
    """Only unwrap single-child div shells. Separate paragraphs retain their boundaries."""
    if node.tag not in _CELLS:
        return None
    while len(kids := _children(node)) == 1 and kids[0].tag == "div":
        node = kids[0]
    if not kids or not all(_inline(c) for c in kids):
        return None
    # Remove cell-edge whitespace only. Spaces between inline children still separate words.
    first = node.children.index(kids[0])
    last = len(node.children) - 1 - tuple(reversed(node.children)).index(kids[-1])
    children = list(node.children[first : last + 1])
    if children[0].tag == "#text":
        children[0] = replace(children[0], text=children[0].text.lstrip())
    if children[-1].tag == "#text":
        children[-1] = replace(children[-1], text=children[-1].text.rstrip())
    return replace(node, tag="span", children=tuple(children))


def _item(left: Node, right: Node) -> Node | None:
    label, value = _cell(left), _cell(right)
    if label is None or value is None:
        return None
    key = text_content(label).strip()
    val = text_content(value).strip()
    # Short text cells distinguish specifications from prose definitions and price tiers.
    if not (0 < len(key) <= 64 and 0 < len(val) <= 120):
        return None
    if key.endswith((".", "!", "?")) or ":" in key.rstrip(":") or val.endswith((".", "?", "!")):
        return None
    if not key[0].isalpha() or key.casefold() == val.casefold():
        return None
    separator = " " if key.endswith((":", "\uff1a")) else ": "
    return Node(
        "li", rect=left.rect, children=(label, Node("#text", text=separator, rect=left.rect), value)
    )


def _pairs(cells: tuple[Node, ...]) -> tuple[Node, ...]:
    items = []
    for left, right in zip(cells[::2], cells[1::2], strict=True):
        item = _item(left, right)
        if item is None:
            return ()
        items.append(item)
    return tuple(items)


def _aligned(cells: tuple[Node, ...]) -> bool:
    """Require actual side-by-side cells, with the same columns on subsequent rows."""
    boxes = [n.rect for n in cells if n.rect is not None]
    if len(boxes) != len(cells):
        return False
    prev_y = None
    for left, right in zip(boxes[::2], boxes[1::2], strict=True):
        if (
            min(left.width, right.width, left.height, right.height) <= 0
            or min(left.y + left.height, right.y + right.height) <= max(left.y, right.y)
            or left.x + left.width > right.x + 2
            or abs(left.x - boxes[0].x) > 8
            or abs(right.x - boxes[1].x) > 8
            or (prev_y is not None and left.y <= prev_y)
        ):
            return False
        prev_y = left.y
    return True


def _flat(node: Node, cells: tuple[Node, ...]) -> tuple[Node, ...]:
    if len(cells) < 4 or len(cells) % 2:
        return ()
    if node.tag == "dl":
        if any(c.tag != ("dt" if i % 2 == 0 else "dd") for i, c in enumerate(cells)):
            return ()
    elif node.tag != "div" or not _aligned(cells):
        return ()
    return _pairs(cells)


def _row(node: Node) -> tuple[Node, ...]:
    if node.tag not in {"div", "li"} or CARD_ITEM in node.attrs or CARD_LIST in node.attrs:
        return ()
    cells = _children(node)
    while len(cells) == 1 and cells[0].tag == "div":
        node = cells[0]
        cells = _children(node)
    if len(cells) not in {2, 4} or not any(c.tag == "div" for c in cells):
        return ()
    # Two divs stacked in an ordinary prose column are just two paragraphs. Require
    # a row layout or distinct label/value cell templates repeated by the sibling rows.
    # A flex container can be vertical and a grid can have a single column: only
    # table-row establishes the cell relationship without consulting the boxes.
    if node.styles.get("display") == "table-row":
        return cells
    if all(_aligned((left, right)) for left, right in zip(cells[::2], cells[1::2], strict=True)):
        return cells
    signature = _shape(cells)
    if all(left != right for left, right in zip(signature[::2], signature[1::2], strict=True)):
        return cells
    return ()


def _shape(cells: tuple[Node, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((c.tag, c.attrs.get("class", "")) for c in cells)


def normalize_key_value_rows(node: Node, *, product: bool = False) -> Node:
    if not node.children or node.tag in _SKIP or CARD_LIST in node.attrs or CARD_ITEM in node.attrs:
        return node
    cells = _children(node)
    if node.tag in {"dl", "div"} and (flat := _flat(node, cells)):
        return replace(node, tag="ul", children=flat)
    # Keep original whitespace around runs. On a mixed-content parent a space between
    # two unrelated inline siblings separates real words.
    result = []
    start = 0
    children = node.children
    while start < len(children):
        child = children[start]
        cells = _row(child)
        first = _pairs(cells) if cells else ()
        if not first:
            result.append(normalize_key_value_rows(child, product=product))
            start += 1
            continue
        end = start + 1
        items = list(first)
        next_row = end
        while next_row < len(children):
            peer = children[next_row]
            if peer.tag == "#text" and not peer.text.strip():
                next_row += 1
                continue
            more = _row(peer)
            if (
                peer.tag != child.tag
                or _shape(more) != _shape(cells)
                or not (pairs := _pairs(more))
            ):
                break
            items.extend(pairs)
            next_row += 1
            end = next_row
        # A lone packaging field needs no peer when each cell independently names
        # its own displayed text and the two boxes actually share a row.
        named = (
            product
            and len(cells) == 2
            and _aligned(cells)
            and all(c.attrs.get("title", "").strip() == text_content(c).strip() for c in cells)
        )
        if len(items) == len(first) and not named:
            result.append(normalize_key_value_rows(child, product=product))
            start += 1
        else:
            if node.tag in {"ol", "ul"} and child.tag == "li":
                result.extend(items)
            else:
                result.append(Node("ul", rect=child.rect, children=tuple(items)))
            start = end
    return with_children(node, tuple(result))
