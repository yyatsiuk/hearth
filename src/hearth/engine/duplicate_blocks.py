"""Keep the fuller copy of a product's repeated purchase panels in the main read."""

from collections import defaultdict
from dataclasses import dataclass

from hearth.engine.product_price import money
from hearth.engine.snapshot import Node, _with_children, walk

_BLOCKS = {"section", "div", "aside"}
_HEADINGS = {"h2", "h3", "h4", "h5", "h6"}
_SKIP = {"table", "ul", "ol", "li", "article", "form", "pre", "code", "blockquote"}
# Two tiers and their quantities can be as short as "$4.99 500-9,999 pieces $2.99 ≥10,000 pieces".
_MIN_CHARS = 32


@dataclass(frozen=True, slots=True)
class _Block:
    path: tuple[int, ...]
    parts: tuple[str, ...]
    size: int
    headed: bool


def _blocks(root: Node) -> list[_Block]:
    found: list[_Block] = []

    def collect(node: Node, path: tuple[int, ...]) -> tuple[str, ...] | None:
        if node.tag in _SKIP or node.tag == "h1" or node.frame_url:
            # The product itself can be wrapped in an article.
            if node.tag == "article":
                for child in node.children:
                    collect(child, (*path, id(child)))
            return None
        parts: list[str] = []
        comparable = True
        for child in node.children:
            child_parts = collect(child, (*path, id(child)))
            if child_parts is None:
                comparable = False
            else:
                parts.extend(child_parts)
        if not comparable:
            return None
        # Distinct link destinations or accessible image labels are distinct content.
        if node.tag in {"img", "a"}:
            parts.insert(
                0,
                repr(
                    (
                        node.tag,
                        *(
                            node.attrs.get(k, "")
                            for k in ("href", "src", "alt", "title", "aria-label")
                        ),
                    )
                ),
            )
        if text := " ".join(node.text.split()):
            parts.append(text)
        chunks = tuple(parts)
        size = sum(map(len, chunks))
        if node.tag in _BLOCKS and len(parts) >= 3 and size >= _MIN_CHARS:
            found.append(
                _Block(
                    path,
                    chunks,
                    size,
                    any(n.tag in _HEADINGS for n in walk(node)),
                )
            )
        return chunks

    collect(root, (id(root),))
    return found


def _panel_roots(root: Node, blocks: list[_Block]) -> tuple[int, int] | None:
    # Identify the two purchase areas by the same two prices AND intervening quantities.
    # A shared shipping sentence on two distinct offers does not identify a side panel.
    tiers: dict[tuple[str, ...], list[_Block]] = defaultdict(list)
    for block in blocks:
        if len(block.parts) <= 12 and sum(money(p) is not None for p in block.parts) >= 2:
            tiers[block.parts].append(block)
    if not tiers:
        return None
    nodes = {id(n): n for n in walk(root)}
    for matches in tiers.values():
        first = matches[0].path
        for other in matches[1:]:
            for left, right in zip(first, other.path, strict=False):
                if left != right:
                    branches = (nodes[left], nodes[right])
                    if any(
                        n.tag in {"h1", "aside"}
                        or n.attrs.get("role") == "complementary"
                        or n.styles.get("position") in {"sticky", "fixed"}
                        for branch in branches
                        for n in walk(branch)
                    ):
                        return left, right
                    break
    return None


def _repeats(short: _Block, full: _Block) -> bool:
    if short.parts == full.parts:
        return True
    # A collapsed summary may omit the body under each subheading. Match all its text
    # in order, sharing both boundaries, so nearby independent sections cannot disappear.
    if not (full.headed and short.headed and short.parts[-1] == full.parts[-1]):
        return False
    remaining = iter(full.parts)
    return all(part in remaining for part in short.parts)


def deduplicate_blocks(root: Node) -> tuple[Node, int]:
    blocks = _blocks(root)
    if not (panels := _panel_roots(root, blocks)):
        return root, 0
    main, side = panels
    # Longest first keeps the fuller block; preorder breaks ties in favour of the first copy.
    order = {id(n): i for i, n in enumerate(walk(root))}
    by_start: dict[tuple[bool, str], list[_Block]] = defaultdict(list)
    removed: set[int] = set()
    for block in sorted(blocks, key=lambda b: (-b.size, order[b.path[-1]])):
        if (main not in block.path and side not in block.path) or removed.intersection(block.path):
            continue
        key = block.parts[0]
        on_side = side in block.path
        if any(_repeats(block, full) for full in by_start[not on_side, key]):
            removed.add(block.path[-1])
        else:
            by_start[on_side, key].append(block)
    if not removed:
        return root, 0

    def strip(node: Node) -> Node:
        return _with_children(node, tuple(strip(c) for c in node.children if id(c) not in removed))

    return strip(root), len(removed)
