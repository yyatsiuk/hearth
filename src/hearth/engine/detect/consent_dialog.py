"""Recognise cookie choices inside visible modals, including those in attached frames."""

import re
from dataclasses import replace

from hearth.engine.content import ContentNode, readable_text
from hearth.engine.detect.verdict import LOADING_TEXT
from hearth.engine.snapshot.dom import with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk

_CHOICE = re.compile(
    r"\b(?:accept|reject|decline|allow|agree|akzeptieren|ablehnen|einwilligen)\b", re.I
)
_PRIVACY = re.compile(r"tracking|privacy|preferences|consent|datenschutz|einwillig", re.I)
_LOADING = re.compile(LOADING_TEXT, re.I)


def _consent(node: Node) -> bool:
    # Without attributes there is no dialog role either, so only the tag can make one.
    if (
        (node.tag != "dialog" and not node.attrs)
        or node.rect is None
        or node.styles.get("visibility") in {"hidden", "collapse"}
    ):
        return False
    # aria-hidden only affects assistive technology. A banner can still be painted
    # with a readable choice (Allbirds); a zero-area hidden template is not a wall.
    if (
        node.styles.get("opacity") == "0"
        or node.styles.get("display") == "none"
        or (
            node.attrs.get("aria-hidden") == "true"
            and (node.rect.width <= 0 or node.rect.height <= 0)
        )
    ):
        return False
    if not (
        node.tag == "dialog"
        or node.attrs.get("role") in {"dialog", "alertdialog"}
        or node.attrs.get("aria-modal") == "true"
    ):
        return False
    shown = [n for n in walk(node) if n.rect is not None]
    message = " ".join(n.text for n in shown).casefold()
    if "cookie" not in message:
        return False
    for n in shown:
        if not (
            n.tag in {"a", "button"}
            or n.attrs.get("role") == "button"
            or (n.tag == "input" and n.attrs.get("type") in {"button", "submit"})
        ):
            continue
        label = " ".join(c.text for c in walk(n) if c.rect is not None)
        label += " " + n.attrs.get("aria-label", "") + " " + n.attrs.get("value", "")
        if _CHOICE.search(label) and ("cookie" in label.casefold() or _PRIVACY.search(message)):
            return True
    return False


def without_consent(snapshot: PageSnapshot, nodes: tuple[Node, ...]) -> PageSnapshot:
    dialogs = {id(n) for n in nodes if _consent(n)}
    if not dialogs:
        return snapshot

    def strip(node: Node) -> Node:
        return with_children(node, tuple(strip(c) for c in node.children if id(c) not in dialogs))

    return replace(snapshot, root=strip(snapshot.root))


def has_page_body(node: ContentNode, *, in_main: bool = False) -> bool:
    """Look for authored text outside site links and furniture, even on a one-line board."""
    if node.tag in {"header", "nav", "footer", "aside"} or node.attrs.get("role") in {
        "banner",
        "navigation",
        "contentinfo",
        "menu",
    }:
        return False
    in_main = (
        in_main or node.tag in {"main", "article", "td", "th"} or node.attrs.get("role") == "main"
    )
    if node.tag == "a":
        # Bare legal links occur even in a site's main region. A linked heading
        # in that region can be its whole reading (an incident card).
        return in_main and any(
            c.tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and readable_text(c).strip()
            for c in node.children
        )
    if not in_main and node.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        return False
    if node.tag in {"main", "article"} and _LOADING.fullmatch(readable_text(node).strip()):
        return False
    return (
        any(c.isalnum() for c in node.text) and not _LOADING.fullmatch(node.text.strip())
    ) or any(has_page_body(c, in_main=in_main) for c in node.children)
