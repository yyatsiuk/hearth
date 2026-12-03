"""Other pages a site appends below the one asked for while the reader scrolls.

TechCrunch's story pages scroll on into the next stories (`news-techcrunch-k8s`,
2026-11-19): during hearth's scroll pass the page appended two whole stories, each its own
wrapper with a headline (`<h1>`) and a `<main>`, beside the first story's headline and
`<main>` in one container, and the address and title moved to the last one. Main-content
selection takes the `<main>` holding 55% of the text: in the capture of 2026-11-16 that was
the appended story (58.5%), and the story asked for was lost; on 2026-11-19 none reached it
and all three stories came back, under the last one's title.

A document has one main region. When a page shows several, side by side in the tree, the
first that holds a tenth of the page's text is the page's (embedded frames are other
documents) and each later one, with the wrapper it came in, is another page if
that wrapper carries its own `<h1>`: the wrapper is the later region's outermost ancestor
that does not also hold the first. Those wrappers go; a later region without a headline
of its own is left alone.
"""

from __future__ import annotations

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

# AP News marks empty header and trending strips `role=main` before its story's region
# (news-apnews-webb); a region with less than this share of the page's text is not one.
_LEAST_SHARE = 0.1


def _main(node: Node) -> bool:
    return node.tag == "main" or node.attrs.get("role") == "main"


def _paths(root: Node) -> list[tuple[Node, ...]]:
    """Paths from `root` to each main region of the page's own document that holds text
    (a tenth of the page's) and is not inside another region."""
    least = len(text_content(root).strip()) * _LEAST_SHARE
    found: list[tuple[Node, ...]] = []
    pending: list[tuple[Node, ...]] = [(root,)]
    while pending:
        path = pending.pop()
        node = path[-1]
        if _main(node):
            if len(text_content(node).strip()) >= least > 0:
                found.append(path)
            continue
        # An embedded frame is another document (Medium's embeds hold challenge pages).
        pending.extend((*path, c) for c in reversed(node.children) if not c.frame_url)
    return found


def _wrapper(first: tuple[Node, ...], later: tuple[Node, ...]) -> Node | None:
    shared = 0
    while shared < min(len(first), len(later)) and first[shared] is later[shared]:
        shared += 1
    if shared == 0 or shared >= len(later):
        return None
    return later[shared]


def _without(node: Node, dropped: frozenset[int]) -> Node:
    children = tuple(_without(c, dropped) for c in node.children if id(c) not in dropped)
    return with_children(node, children)


def prune_appended_pages(root: Node) -> tuple[Node, int]:
    """`root` without pages appended after its first main region, and how many went."""
    paths = _paths(root)
    if len(paths) < 2:
        return root, 0
    wrappers = (_wrapper(paths[0], later) for later in paths[1:])
    dropped = frozenset(
        id(wrapper)
        for wrapper in wrappers
        if wrapper is not None and any(n.tag == "h1" for n in walk(wrapper))
    )
    if not dropped:
        return root, 0
    return _without(root, dropped), len(dropped)
