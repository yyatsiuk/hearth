"""Count the visible text of a Markdown passage the way the reader counts page text."""

import re
from collections.abc import Iterator

from lxml import html
from lxml.html.defs import block_tags
from markdown_it import MarkdownIt

from hearth.engine.content import HIDDEN_STYLE, content_units

_MARKDOWN = MarkdownIt("commonmark").enable(["table", "strikethrough"])
# An inline edit (ins/del) keeps a word together. Table cells and line breaks divide words.
# Python splits words on these controls, but an HTML parser may drop them, as lxml's does on
# Windows. Replacing them first gives the same count on every system.
_SPLITTING_CONTROLS = re.compile("[\x0b\x0c\x1c-\x1f]")
_BOUNDARIES = (block_tags - {"ins", "del"}) | {"br", "article", "section", "main"}


def _visible(node: html.HtmlElement) -> Iterator[str]:
    if (
        not isinstance(node.tag, str)
        or node.tag in {"script", "style", "template", "head", "noscript"}
        or "hidden" in node.attrib
        or HIDDEN_STYLE.search(node.get("style", ""))
    ):
        return
    if node.tag in _BOUNDARIES:
        yield " "
    yield node.text or ""
    for child in node:
        yield from _visible(child)
        yield child.tail or ""
    if node.tag in _BOUNDARIES:
        yield " "


def visible_text(markdown: str) -> str:
    """Discard markup and link destinations, preserving labels, code and cell boundaries."""
    rendered = _MARKDOWN.render(_SPLITTING_CONTROLS.sub(" ", markdown))
    root = html.document_fromstring(f"<html><body>{rendered}</body></html>")
    return "".join(_visible(root))


def visible_words(markdown: str) -> int:
    return content_units(visible_text(markdown))
