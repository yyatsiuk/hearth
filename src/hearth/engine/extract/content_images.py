"""Identify main-content pictures whose visual information was not read as text."""

import re
from urllib.parse import unquote, urlsplit

from hearth.engine.content import ContentNode, ContentTree

_SUBJECT = re.compile(
    r"(?<![a-z])(?:tables?|fares?|timetables?|menus?|prices?|pricelists?)(?![a-z])"
)
_DECORATION = re.compile(r"(?<![a-z])(?:logos?|icons?|badges?|shapes?|avatars?|banners?)(?![a-z])")
# Keep complete, usable URLs. A long address can use the room for several short ones.
_MAX_REFERENCES = 8
_REFERENCE_CHARS = 1100


def content_images(tree: ContentTree, words: int) -> tuple[str, dict[str, str]] | None:
    """Named data figures, or several large illustrations surrounded by very little text."""
    photos: dict[str, tuple[str, bool]] = {}
    stack = [(tree.root, False)]
    while stack:
        node, linked = stack.pop()
        if node.tag in {"aside", "footer", "header", "nav", "button"} or node.attrs.get("role") in {
            "navigation",
            "banner",
            "contentinfo",
            "complementary",
            "button",
        }:
            continue
        if node.tag == "img":
            _consider(node, linked, tree, photos)
        else:
            stack.extend((c, linked or node.tag == "a") for c in reversed(node.children))

    # Photo-heavy prose and inline icons are common. An unlabelled gallery needs both
    # several unlinked figure-sized images and little text per distinct picture.
    gallery = len(photos) >= 2 and words <= 24 * len(photos)
    figures = [(src, alt) for src, (alt, named) in photos.items() if named or gallery]
    if not figures:
        return None
    lines: list[str] = []
    used = 0
    for src, alt in figures:
        description = alt[:79] + "…" if len(alt) > 80 else alt or "(no alt text)"
        line = f"{src} — {description}"
        if len(lines) < _MAX_REFERENCES and used + len(line) + 1 <= _REFERENCE_CHARS:
            lines.append(line)
            used += len(line) + 1
    if omitted := len(figures) - len(lines):
        lines.append(f"{omitted} more image references omitted.")
    return f"content_images:{len(figures)}", {"image_references": "\n".join(lines)}


def _consider(
    node: ContentNode, linked: bool, tree: ContentTree, photos: dict[str, tuple[str, bool]]
) -> None:
    # Distillation has resolved and validated src and removed hidden nodes.
    src = node.attrs.get("src", "")
    if not src.startswith(("https://", "http://")) or src in tree.diagrams:
        return
    try:
        width = float(node.attrs.get("rendered-width", "0"))
        height = float(node.attrs.get("rendered-height", "0"))
    except ValueError:
        return
    if not (width >= 96 and height >= 32):
        return
    alt = " ".join(node.attrs.get("alt", "").split())
    path = unquote(urlsplit(src).path).casefold()
    if _DECORATION.search(alt.casefold()) or _DECORATION.search(path.rsplit("/", 1)[-1]):
        return
    parts = path.rsplit("/", 2)
    # Directories such as Osaka Metro's /price/ hold generically numbered images.
    # A visit-page photo caption ("a person sitting at a table") does not name tabular data.
    label = alt.casefold()
    named = bool(
        _SUBJECT.search(parts[-1])
        or (len(parts) >= 2 and _SUBJECT.fullmatch(parts[-2]))
        or (_SUBJECT.search(label) and (len(label.split()) <= 6 or _SUBJECT.match(label)))
    )
    if named or (not linked and width >= 200 and height >= 100):
        photos.setdefault(src, (alt, named))
