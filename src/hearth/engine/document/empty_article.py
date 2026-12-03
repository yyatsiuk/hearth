"""An empty article behind a loading screen can leave a perfectly readable revision banner."""

import re

from hearth.engine.content import ContentNode, content_units
from hearth.engine.detect.verdict import Verdict
from hearth.engine.extract.page_completeness import visible
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import BlockInfo

_INDICATOR = re.compile(r"(?:^|[-_ ])(?:spinner|throbber|loader)(?:$|[-_ ])", re.I)
# A compact title bar and metadata group surround the article. Unknown sibling
# text, including an unmarked div containing a one-line bulletin, stays readable.
_FURNITURE = {"article", "h1", "header", "nav", "aside", "footer", "form", "button", "time"}
_METADATA = re.compile(r"(?:metadata|meta|title[-_]?bar)$", re.I)
_REVISION = re.compile(r"(?:revision|edition|version)\s+[\d.]+", re.I)


def _only_furniture(node: ContentNode) -> bool:
    if (
        node.tag in _FURNITURE
        or node.attrs.get("role") in {"toolbar", "banner", "navigation", "status"}
        or any(_METADATA.search(c) for c in node.attrs.get("class", "").split())
    ):
        return True
    if node.text.strip() and not _REVISION.fullmatch(node.text.strip()):
        return False
    return all(_only_furniture(child) for child in node.children)


def _loading_screen(snapshot: PageSnapshot) -> bool:
    width, height = snapshot.viewport
    for node in visible(snapshot.root):
        r = node.rect
        # An inline progress indicator may belong to a secondary widget. The loader
        # on e-Gov covers the viewport while its empty article is waiting for data.
        if not (
            r
            and node.styles.get("position") == "fixed"
            and r.x <= 0
            and r.y <= 0
            and r.x + r.width >= width
            and r.y + r.height >= height
        ):
            continue
        if any(
            n.tag == "progress"
            or n.attrs.get("role") == "progressbar"
            or _INDICATOR.search(n.attrs.get("class", ""))
            for n in visible(node)
        ):
            return True
    return False


def _article_shell(article: Node) -> bool:
    # In the next loading stage the identifier and title are already drawn. The
    # following body still consists entirely of comment placeholders.
    nodes = iter(visible(article))
    before: list[str] = []
    for node in nodes:
        if node.tag == "h1":
            title = {id(n) for n in visible(node)}
            return content_units(" ".join(before)) <= 30 and not any(
                n.text.strip() for n in nodes if id(n) not in title
            )
        if node.text.strip():
            before.append(node.text)
    return not before


def unrendered_article(
    snapshot: PageSnapshot, retained: ContentNode, retained_units: int
) -> Verdict | None:
    """Called only when selection kept less than one quarter of the visible text."""
    # A full loading overlay can also sit above a useful second pane, even one
    # marked up only with divs. The loading shell is short (76 to 111 units on e-Gov).
    if retained_units > 120 or not _loading_screen(snapshot):
        return None
    main = next(
        (n for n in visible(snapshot.root) if n.tag == "main" or n.attrs.get("role") == "main"),
        None,
    )
    if main is None:
        return None
    articles = [n for n in visible(main) if n.tag == "article"]
    if len(articles) != 1 or not _article_shell(articles[0]):
        return None
    if not _only_furniture(retained):
        return None
    return Verdict(
        "error",
        BlockInfo(
            kind="not_rendered",
            evidence="A loading screen still covered the page. The article body had no text"
            " when reading stopped.",
            suggestion="Try the page again later.",
        ),
    )
