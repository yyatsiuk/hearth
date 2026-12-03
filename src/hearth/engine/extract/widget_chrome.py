"""Labels of discarded widgets and an unmarked policy menu at the end of a page."""

import re
from urllib.parse import urlsplit

from hearth.engine.extract.article_body import is_article_body
from hearth.engine.extract.drawn_tables import row_cells, table_rows
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk
from hearth.engine.urls import clean_url

_FIELDS = {"input", "select", "textarea"}
_TEXT_INPUTS = {"text", "search", "email", "tel", "url", "password", "number"}


def _discarded_field(node: Node) -> bool:
    if node.tag == "select":
        # An external results widget has any readable selection attached to the result
        # by selected_state. An ordinary form may display its selected option as a value.
        return bool(node.attrs.get("aria-controls"))
    if node.tag == "textarea":
        return not (node.input_value or text_content(node).strip())
    return (
        node.tag == "input"
        and node.attrs.get("type", "text").lower() in _TEXT_INPUTS
        and not (node.input_value or node.attrs.get("value"))
    )


def orphan_control_label(parent: Node) -> Node | None:
    """A lone label would survive when its only neighbour, the widget, is omitted."""
    if len(parent.children) < 2 or not any(c.tag in _FIELDS for c in parent.children):
        return None
    parts = [c for c in parent.children if c.tag != "#text" or c.text.strip()]
    if len(parts) != 2:
        return None
    field, label = parts if parts[0].tag in _FIELDS else reversed(parts)
    if not _discarded_field(field):
        return None
    if label.tag == "label":
        linked = field.attrs.get("id") and label.attrs.get("for") == field.attrs["id"]
        if linked and all(n.tag in {"label", "#text", "span"} for n in walk(label)):
            return label
    if parent.tag == "label" and all(n.tag in {"#text", "span"} for n in walk(label)):
        return label
    # Old forms put the search prompt in an anonymous text node (Hacker News).
    search = field.attrs.get("type") == "search" or field.attrs.get("name") in {
        "q",
        "query",
        "search",
    }
    search_prompt = (
        parent.tag == "form" and search and re.fullmatch(r"\s*[^\n:]{1,40}:\s*", label.text)
    )
    return label if label.tag == "#text" and search_prompt else None


_POLICY = re.compile(
    r"privacy(?: policy| notice)?|terms(?: of (?:use|service))?|legal(?: notice)?|"
    r"security|(?:community )?guidelines|contact(?: us)?",
    re.I,
)


def _policy_links(node: Node, base: str) -> bool:
    if node.tag not in {"span", "div", "center", "td", "p"} or len(node.children) < 5:
        return False
    parts = [c for c in node.children if c.tag != "#text" or c.text.strip()]
    if len(parts) < 5 or len(parts) % 2 == 0:
        return False
    links = parts[::2]
    if not all(c.tag == "a" and c.attrs.get("href") for c in links) or not all(
        c.tag == "#text" and c.text.strip() in {"|", "·", "•"} for c in parts[1::2]
    ):
        return False
    # The final row of a legacy layout mixes policies with a few other site services.
    # A bibliography can also be all links. Require distinct utility labels, including
    # one for the publisher itself, and at least half the destinations to be utilities.
    policy = {
        name: a for a in links if _POLICY.fullmatch(name := text_content(a).strip().casefold())
    }
    return (
        len(policy) >= 2
        and len(policy) * 2 >= len(links)
        and any(
            urlsplit(clean_url(a.attrs["href"], base) or "").netloc == urlsplit(base).netloc
            for a in policy.values()
        )
    )


def _content_boundary(node: Node) -> bool:
    if node.tag == "main" or node.attrs.get("role") == "main":
        return True
    if node.tag == "table":
        # Follow a single-cell layout table, never a data table's last cell or notes.
        if any(c.tag in {"caption", "thead", "tfoot"} for c in node.children):
            return True
        return any(len(tuple(row_cells(row))) > 1 for row in table_rows(node))
    return node.tag in {
        "article",
        "ul",
        "ol",
        "figure",
        "details",
        "blockquote",
        "pre",
        "th",
    } or is_article_body(node)


def _last_branch(node: Node) -> list[Node]:
    if node.frame_url or node.tag == "img":
        return [node]
    for child in reversed(node.children):
        if path := _last_branch(child):
            return [*path, node]
    return [node] if node.text.strip() else []


def trailing_policy_row(nodes: list[Node], ends: dict[int, int], base: str) -> Node | None:
    """Look only on the last readable branch; a later paragraph or frame ends the search."""
    if not nodes:
        return None
    path = _last_branch(nodes[0])
    row = next((node for node in path if _policy_links(node, base)), None)
    if row is None or path[0].frame_url or any(_content_boundary(n) for n in path):
        return None
    # A policy directory may be the page itself. Require an independent body, and
    # keep an author's final set of sources introduced by its own heading.
    has_body = False
    heading_end = 0
    last_text = -1
    for i, prior in enumerate(nodes):
        if prior is row:
            break
        if prior.tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            heading_end = ends[id(prior)]
        if prior.text.strip():
            last_text = i
        if not has_body and (
            prior.tag in {"p", "li", "td", "dd"}
            and ends[id(prior)] < ends[id(row)]
            and text_content(prior).strip()
        ):
            has_body = True
    return row if has_body and last_text >= heading_end else None
