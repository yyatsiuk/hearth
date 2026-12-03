"""Read an HTTP response through the browser path's distiller, without a browser.

The distiller works on a `PageSnapshot`: a DOM tree with each node's layout box and a few
computed styles. A plain response has neither, so this builds a layout-free snapshot:
every rendered node gets the same full-width box, which leaves the geometry rules neutral
(no node is a narrow side column or a short top or bottom bar), and the styles come from
what the markup itself says (`hidden`, inline `display`, `visibility`, `opacity`,
`position`). What the distiller then decides from tags, roles, classes, link density and
text is the same as for a rendered page. What only rendering knows (style sheets, scripts,
frames, measured image sizes) is missing; a host's record of agreeing comparisons with the
browser is what makes that acceptable (docs/DESIGN.md section 5, HTTP first).
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterator
from dataclasses import dataclass

import lxml.etree
import lxml.html

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.cell_variants import CellStyles
from hearth.engine.snapshot.dom import flatten_dom
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, ScrapeOptions

VIEWPORT = (1280, 900)
# Every rendered node: full width (never a side column), taller than an edge bar.
_BOX = Rect(0.0, 200.0, float(VIEWPORT[0]), 400.0)
# An image without width and height attributes: visible, but not figure-sized.
_IMAGE = (100.0, 100.0)
# Bound the parse for pathological pages; a browser read handles them instead.
MAX_ELEMENTS = 80_000
_NOT_RENDERED = {
    "head",
    "title",
    "meta",
    "link",
    "base",
    "script",
    "style",
    "template",
    "noscript",
}
_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w-]+)""", re.I)
_HEADER_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w-]+)""", re.I)
_XML_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>")
_STYLE = re.compile(r"\s*([\w-]+)\s*:\s*([^;]+)")


class TooLarge(ValueError):
    """The page has more elements than a plain read is allowed to build."""


def _encoding(raw: RawResource) -> str:
    declared = _HEADER_CHARSET.search(raw.headers.get("content-type", ""))
    sniffed = _CHARSET.search(raw.body[:4096])
    name = declared[1] if declared else sniffed[1].decode("ascii") if sniffed else "utf-8"
    try:
        return codecs.lookup(name).name
    except LookupError:
        return "utf-8"


def _text(raw: RawResource) -> str:
    text = raw.body.decode(_encoding(raw), errors="replace").lstrip("﻿")
    # lxml refuses str input that still declares an encoding; NUL ends libxml2's input.
    return _XML_DECLARATION.sub("", text, count=1).replace("\x00", "�")


def _styles(element: lxml.html.HtmlElement) -> dict[str, str]:
    styles = {
        name.lower(): value.strip().lower().removesuffix("!important").strip()
        for name, value in _STYLE.findall(element.get("style", ""))
        if name.lower() in {"display", "visibility", "opacity", "position", "content-visibility"}
    }
    hidden = element.get("hidden")
    # `hidden="until-found"` stays findable in the page, like a closed <details>.
    if hidden is not None and hidden.lower() != "until-found":
        styles["display"] = "none"
    if element.tag == "dialog" and element.get("open") is None:
        styles["display"] = "none"
    if element.tag == "input" and element.get("type", "").lower() == "hidden":
        styles["display"] = "none"
    return styles


def _number(value: str | None) -> float | None:
    match = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:px)?\s*$", value or "")
    return float(match[1]) if match else None


def _box(element: lxml.html.HtmlElement) -> Rect:
    if element.tag not in {"img", "svg"}:
        return _BOX
    width, height = _number(element.get("width")), _number(element.get("height"))
    if (width is None or height is None) and element.tag == "svg":
        view = (element.get("viewbox") or element.get("viewBox") or "").replace(",", " ").split()
        if len(view) == 4 and all(_number(part) is not None for part in view[2:]):
            width, height = _number(view[2]), _number(view[3])
    if width is None or height is None:
        width, height = _IMAGE
    return Rect(_BOX.x, _BOX.y, width, height)


def _tag(element: lxml.etree._Element) -> str | None:
    tag = element.tag
    if not isinstance(tag, str):
        return None  # comments, processing instructions and entities carry no content
    return tag.rsplit("}", 1)[-1].lower()


def _text_node(text: str | None, rendered: bool) -> tuple[Node, ...]:
    if not text:
        return ()
    return (Node("#text", text=text, rect=_BOX if rendered else None),)


@dataclass(slots=True)
class _Open:
    """An element whose children are being built (lxml proxies have no stable identity)."""

    element: lxml.html.HtmlElement
    tag: str
    styles: dict[str, str]
    shown: bool
    children: list[Node]
    rest: Iterator[lxml.html.HtmlElement]
    in_cell: bool = False

    def node(self) -> Node:
        return Node(
            self.tag,
            {str(k): str(v) for k, v in self.element.attrib.items()},
            rect=_box(self.element) if self.shown else None,
            styles=self.styles,
            children=tuple(self.children),
        )


def _open(
    element: lxml.html.HtmlElement,
    tag: str,
    rendered: bool,
    sheet: CellStyles,
    in_cell: bool = False,
) -> _Open:
    styles = _styles(element)
    # A cell's screen-size variants: the one the page's own style hides is not shown
    # (bundesliga.com team names; cell_variants.py). Elsewhere the markup alone decides.
    if in_cell and "display" not in styles and sheet.hidden(element.get("class", "")):
        styles["display"] = "none"
    shown = rendered and tag not in _NOT_RENDERED and styles.get("display") != "none"
    return _Open(
        element,
        tag,
        styles,
        shown,
        list(_text_node(element.text, shown)),
        iter(element),
        in_cell or tag in {"td", "th"},
    )


def _build(root: lxml.html.HtmlElement) -> Node:
    """Convert lxml's tree depth first without recursion; hidden subtrees have no boxes."""
    sheet = CellStyles(float(VIEWPORT[0]), [style.text_content() for style in root.iter("style")])
    stack = [_open(root, _tag(root) or "html", True, sheet)]
    count = 1
    while True:
        top = stack[-1]
        child = next(top.rest, None)
        if child is None:
            stack.pop()
            node = top.node()
            if not stack:
                return node
            stack[-1].children.append(node)
            stack[-1].children.extend(_text_node(top.element.tail, stack[-1].shown))
            continue
        tag = _tag(child)
        if tag is None:
            top.children.extend(_text_node(child.tail, top.shown))
            continue
        count += 1
        if count > MAX_ELEMENTS:
            raise TooLarge(f"More than {MAX_ELEMENTS} elements")
        stack.append(_open(child, tag, top.shown, sheet, top.in_cell))


_HEAD_CONTENT = {"base", "link", "meta", "noscript", "script", "style", "template", "title"}


def _close_head(document: lxml.html.HtmlElement) -> None:
    """Move page content that libxml2 left in <head> into <body>, as an HTML5 parser does.

    Pages may omit <body> (danluu.com); libxml2 then keeps <header> and <main> in <head>,
    where the distiller drops everything. HTML5 closes the head at the first element that
    does not belong there, and everything after it goes to the body.
    """
    head = document.find("head")
    if head is None:
        return
    children = list(head)
    first = next(
        (i for i, child in enumerate(children) if _tag(child) not in _HEAD_CONTENT | {None}),
        None,
    )
    if first is None:
        return
    body = document.find("body")
    if body is None:
        body = lxml.html.Element("body")
        head.addnext(body)
    for index, child in enumerate(children[first:]):
        body.insert(index, child)


def layout_free_snapshot(raw: RawResource) -> PageSnapshot:
    """The response as a snapshot the distiller can read; raises ValueError if unparsable."""
    # libxml2 drops everything below depth 256 by default; Chrome keeps such pages, and
    # the input is already capped (client.HTML_CAP), so the larger limits are bounded.
    parser = lxml.html.HTMLParser(
        recover=True, remove_comments=True, remove_pis=True, no_network=True, huge_tree=True
    )
    try:
        document = lxml.html.document_fromstring(_text(raw), parser=parser)
    except (lxml.etree.ParserError, lxml.etree.XMLSyntaxError) as exc:
        raise ValueError(f"Unparsable HTML: {exc}") from exc
    _close_head(document)
    # Some servers flush the component stream after </html>. Chrome keeps those scripts
    # in the page; libxml creates a second html root. Keep only inert tab data from it.
    if document.getnext() is not None and document.xpath('.//*[@role="tablist"]'):
        for sibling in document.itersiblings():
            for script in sibling.xpath(".//script[not(ancestor::template or ancestor::noscript)]"):
                if not script.get("src") and (script.text or "").lstrip().startswith(
                    "self.__next_f.push("
                ):
                    script.tail = None
                    document.append(script)
    title = document.findtext(".//title") or ""
    root = flatten_dom(_build(document))
    return PageSnapshot(
        url=raw.url,
        final_url=raw.final_url,
        root=root,
        http_status=raw.status,
        headers=raw.headers,
        title=" ".join(title.split()),
        viewport=VIEWPORT,
        # Tall enough that no box sits on the page-bottom edge band.
        scroll_size=(VIEWPORT[0], 100_000),
        captured_at=raw.fetched_at,
    )


def read_plain(raw: RawResource, options: ScrapeOptions) -> Document:
    """Extract like the browser tier does; the caller decides whether to trust the result."""
    snapshot = layout_free_snapshot(raw)
    document = from_snapshot(snapshot, options)
    return replace_meta(document)


def replace_meta(document: Document) -> Document:
    return document.model_copy(
        update={"tier": "direct", "meta": {**document.meta, "html_source": "http_first"}}
    )
