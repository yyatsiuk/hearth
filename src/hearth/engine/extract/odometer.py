"""Read the glyph inside each digit's clipping window, preserving separators."""

from dataclasses import replace

from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk


def _has(node: Node, name: str) -> bool:
    return name in node.attrs.get("class", "").split()


def _glyph(digit: Node) -> str | None:
    clip = next((n.rect for n in walk(digit) if _has(n, "odometer-digit-inner")), None)
    if not clip or clip.height <= 0:
        return None
    # A moving reel can show parts of two glyphs. The one covering most of the
    # window is the displayed digit; the spacer and the translated-away glyphs are not.
    visible = 0.0
    glyph = None
    for item in walk(digit):
        box = item.rect
        if box and _has(item, "odometer-value"):
            overlap = min(box.y + box.height, clip.y + clip.height) - max(box.y, clip.y)
            if overlap > visible:
                visible, glyph = overlap, text_content(item)
    return glyph


def reel_value(node: Node) -> Node | None:
    if not {"odometer", "odometer-inside"}.intersection(node.attrs.get("class", "").split()):
        return None
    parts = []
    for child in node.children:
        if _has(child, "odometer-digit"):
            if (glyph := _glyph(child)) is None:
                return None
            parts.append(glyph)
        elif _has(child, "odometer-formatting-mark"):
            parts.append(text_content(child))
        elif not (child.tag.startswith("::") or (child.tag == "#text" and not child.text.strip())):
            return None
    if not parts:
        return None
    return replace(node, children=(Node("#text", text="".join(parts), rect=node.rect),))
