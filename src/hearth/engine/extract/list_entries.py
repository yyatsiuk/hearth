"""What a list shows, in order: its items, and what the page put beside or around them.

HTML allows only `<li>` in a list, but browsers show anything put there: collapsed sections with
their tables (the region profiles of data.un.org), bare links, items inside a wrapper element.
"""

from dataclasses import replace

from hearth.engine.content import Block, ContentNode

_LISTS = frozenset({"ul", "ol"})
_ITEM = frozenset({"li"})
_LINKED = _ITEM | {"td", "th"}


def spread(node: ContentNode, items: frozenset[str]) -> tuple[ContentNode, ...] | None:
    """A wrapper's items with what stands beside them, or None when it holds no item."""
    if node.tag in items:
        return (node,)
    if node.tag in _LISTS or node.tag == "table":
        return None
    parts = [(child, spread(child, items)) for child in node.children]
    if all(found is None for _, found in parts):
        return None
    flat = tuple(part for child, found in parts for part in found or (child,))
    if node.tag != "a":
        return flat
    # A link around an item is a link inside it, where Markdown can write it.
    return tuple(
        replace(part, children=(replace(node, children=part.children),))
        if part.tag in _LINKED
        else part
        for part in flat
    )


def is_blank(node: ContentNode) -> bool:
    return node.tag == "#text" and not node.text.strip()


def list_entries(node: ContentNode) -> tuple[ContentNode, ...]:
    """The list's `<li>` items, and a plain block for each run of anything else between them.

    A list directly after an item is that item's: browsers show it indented below.
    """
    entries: list[ContentNode] = []
    run: list[ContentNode] = []

    def close_run() -> None:
        if not all(map(is_blank, run)):
            entries.append(Block("div", children=tuple(run)))
        run.clear()

    for part in (part for child in node.children for part in spread(child, _ITEM) or (child,)):
        if part.tag == "li":
            close_run()
            entries.append(part)
        elif part.tag in _LISTS and entries and entries[-1].tag == "li" and all(map(is_blank, run)):
            run.clear()
            entries[-1] = replace(entries[-1], children=(*entries[-1].children, part))
        else:
            run.append(part)
    close_run()
    return tuple(entries)
