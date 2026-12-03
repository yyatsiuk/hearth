"""Remove gallery caption variants already carried by the photo's rendered alt text."""

from __future__ import annotations

import re

from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk
from hearth.engine.urls import clean_url

_GALLERY = re.compile(r"(?:^|[\s_-])(?:gallery|carousel)(?:\s|$)", re.I)
_VARIANTS = {"caption-full", "caption-truncated", "credit"}
_INLINE = {"#text", "a", "b", "br", "em", "i", "small", "span", "strong"}


def _classes(node: Node) -> list[str]:
    return node.attrs.get("class", "").lower().split()


def _is_gallery(node: Node) -> bool:
    return any(_GALLERY.search(node.attrs.get(key, "")) for key in ("class", "id"))


def _text_only(node: Node) -> bool:
    # Markdown reads code and equations as text instead of rendering their child images.
    return (
        node.tag in {"pre", "code", "math", "mjx-container"}
        or "data-tex" in node.attrs
        or "katex" in _classes(node)
    )


def _image_alts(root: Node) -> tuple[str, ...]:
    alts = []
    pending = [root]
    while pending:
        node = pending.pop()
        if _text_only(node) or (node is not root and _is_gallery(node)):
            continue
        pending.extend(node.children)
        if node.tag != "img" or not node.rect or min(node.rect.width, node.rect.height) <= 1:
            continue
        alt = " ".join(node.attrs.get("alt", "").split())
        # A long alt and a usable source survive both Markdown image settings.
        if len(alt.split()) >= 3 and clean_url(
            node.attrs.get("src", ""), "https://example.invalid"
        ):
            alts.append(alt)
    return tuple(alts)


def _caption_text(node: Node) -> str:
    # A linked credit or any other embedded content can't be replaced with plain alt text.
    if node.tag not in {"div", "p", "span", "figcaption", "small"}:
        return ""
    # A caption may wrap its text in one paragraph (Chron's car-sales gallery).
    children = [c for c in node.children if c.tag != "#text" or c.text.strip()]
    if not node.text.strip() and len(children) == 1 and children[0].tag == "p":
        node = children[0]
    parts = [node.text]
    for child in node.children:
        if any(n.tag not in _INLINE or (n.tag == "a" and n.attrs.get("href")) for n in walk(child)):
            return ""
        label = text_content(child)
        if "more-caption" in _classes(child) and label.strip(" ….").lower() in {"more", "less"}:
            continue
        parts.append(label)
    return " ".join("".join(parts).split())


def _matches_alt(node: Node, variant: str, alts: tuple[str, ...]) -> bool:
    text = _caption_text(node)
    if variant == "caption-truncated":
        text = text.removesuffix("...").removesuffix("…").rstrip()
    if not text:
        return False
    if variant == "credit":
        return any(f" {text} " in f" {alt} " for alt in alts)
    return any(alt == text or alt.startswith(text + " ") for alt in alts)


def prune_gallery_captions(root: Node) -> tuple[Node, int]:
    """Keep each photo and its full description, including any credit or rights notice."""
    removed = 0

    def visit(node: Node, gallery: tuple[str, ...], alts: tuple[str, ...]) -> Node | None:
        nonlocal removed
        if not node.children or _text_only(node) or (node.tag == "a" and node.attrs.get("href")):
            return node
        classes = _classes(node)
        if _is_gallery(node):
            gallery, alts = _image_alts(node), ()
        if gallery:
            if node.tag in {"figure", "li"} or "slide" in classes:
                alts = _image_alts(node)
            elif "control-panel" in classes or "caption-remote" in classes:
                # The shared control panel mirrors the currently selected slide (Chron).
                alts = gallery
            if alts and any(_matches_alt(node, v, alts) for v in _VARIANTS.intersection(classes)):
                removed += 1
                return None
        return with_children(
            node, tuple(clean for c in node.children if (clean := visit(c, gallery, alts)))
        )

    return visit(root, (), ()) or root, removed
