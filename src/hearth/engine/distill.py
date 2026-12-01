"""Recall-first extraction using semantics, visibility, layout and link density."""

import re
from dataclasses import dataclass, replace
from typing import Literal
from urllib.parse import urlsplit

from hearth.engine.appended_pages import prune_appended_pages
from hearth.engine.article_chrome import prune_article_chrome
from hearth.engine.article_tail import prune_article_tail
from hearth.engine.code_blocks import normalize_code_blocks
from hearth.engine.code_fields import (
    is_code_contenteditable,
    is_code_textarea,
    is_editor_ancestor,
    is_form_contenteditable,
    is_ordinary_form,
    promote_contenteditable,
    promote_textarea,
)
from hearth.engine.code_lines import code_lines
from hearth.engine.collapsed_panels import Panels, reading_panels
from hearth.engine.content import Block, ContentNode, ContentTree, Inline
from hearth.engine.drawn_tables import (
    citation_summary,
    empty_table,
    filtered_checkbox_row,
    is_cell,
    is_table,
    normalize_div_table,
    normalize_grid,
    tooltip_label,
)
from hearth.engine.gallery_captions import prune_gallery_captions
from hearth.engine.inline_text import spaced
from hearth.engine.key_value_rows import normalize_key_value_rows
from hearth.engine.main_table import table_landmark
from hearth.engine.open_times import as_lists, open_time_groups, time_items
from hearth.engine.option_values import promote_option_groups, with_option_groups
from hearth.engine.product_grids import reorder_and_cap_product_grids
from hearth.engine.product_price import without_duplicate_prices
from hearth.engine.result_cards import CARD_LIST, bind_result_cards, display_value, schedule_label
from hearth.engine.schedule_rows import weekday_rows
from hearth.engine.selected_state import with_selected_state
from hearth.engine.side_lists import prune_side_lists
from hearth.engine.snapshot import Node, PageSnapshot, Rect, _with_children, text_content, walk
from hearth.engine.statute_headings import as_heading, with_adjacent_heading
from hearth.engine.story_lists import prune_story_lists
from hearth.engine.urls import clean_url
from hearth.models import Mode

_DROP = {
    "script",
    "style",
    "template",
    "noscript",
    "svg",
    "canvas",
    "select",
    "textarea",
    "button",
    "object",
    "embed",
    "head",
}
_BLOCKS = {
    "p",
    "div",
    "section",
    "article",
    "aside",
    "main",
    "body",
    "table",
    "tr",
    "td",
    "th",
    "ul",
    "ol",
    "li",
    "dl",
    "dt",
    "dd",
    "pre",
    "blockquote",
    "details",
    "summary",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
}
_LANDMARKS = {"navigation", "banner", "contentinfo", "complementary", "dialog", "menu"}
_HINT = re.compile(r"\b(cookie|consent|newsletter|share|related|breadcrumb|promo|sidebar)\b")
# Consent managers name themselves inside longer ids ("CybotCookiebotDialog" on dl.acm.org).
_CONSENT = re.compile(r"cookie|consent")
# A class that names a part the element has or lacks ("with-sidebar", "has-toc", "no-nav").
_CONTAINS = re.compile(r"(?:with|has|no|without)[-_]", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DistillResult:
    tree: ContentTree
    main_confidence: float
    removed_blocks: int
    warnings: tuple[str, ...]
    links: tuple[str, ...]
    # Other pages the site appended below this one, removed (appended_pages.py).
    appended_pages: int = 0
    # Other-product recommendation cards omitted past the first three (product_grids.py).
    omitted_product_cards: int = 0


def _revealable(node: Node) -> bool:
    # Hidden panels are still reading material; never click to reveal them.
    return (
        node.tag == "details"
        or node.attrs.get("role") == "tabpanel"
        or "accordion" in node.attrs.get("class", "").lower()
    )


def _details_rendered(node: Node, *, deferred_layout: bool) -> bool:
    # A closed <details> still lays out its <summary>; no box on itself or any child
    # means the element (or an ancestor) is display:none (pkg.go.dev notAtLatest badge).
    return (
        node.rect is not None
        or deferred_layout
        or any(child.rect is not None for child in node.children)
    )


def _aside_bounds(node: Node) -> Rect | None:
    if node.rect and node.rect.width > 0 and node.rect.height > 0:
        return node.rect
    # Floated rail cards can sit outside a zero-height, full-width aside wrapper.
    boxes: list[Rect] = []
    pending = list(node.children)
    while pending:
        child = pending.pop()
        if child.tag == "#text" and not child.text.strip():
            continue
        if child.rect and child.rect.width > 0 and child.rect.height > 0:
            boxes.append(child.rect)
        else:
            pending.extend(child.children)
    if not boxes:
        return None
    x, y = min(b.x for b in boxes), min(b.y for b in boxes)
    return Rect(x, y, max(b.x + b.width for b in boxes) - x, max(b.y + b.height for b in boxes) - y)


def _resource_name(url: str) -> str:
    name = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    return re.sub(r"\.(?:pdf|html?|txt|md|tex|epub|docx?|odt|zip)$", "", name, flags=re.I)


def _document_resources(anchors: list[Node], url: str) -> bool:
    # A compact set of formats for the current document is content, even in a rail.
    anchors = [anchor for anchor in anchors if anchor.attrs.get("href")]
    name = _resource_name(url)
    if not name or not 2 <= len(anchors) <= 6:
        return False
    matching = []
    for anchor in anchors:
        target = clean_url(anchor.attrs.get("href", ""), url)
        if target and _resource_name(target) == name:
            matching.append(anchor)
    return (
        len(matching) >= 2
        and len(matching) * 2 >= len(anchors)
        and any(
            "download" in anchor.attrs
            or anchor.attrs.get("type") == "application/pdf"
            or re.search(r"(?:^|[\s_-])download(?:[\s_-]|$)", anchor.attrs.get("class", ""))
            or urlsplit(anchor.attrs.get("href", "")).path.lower().endswith(".pdf")
            for anchor in matching
        )
    )


def _hints(node: Node) -> str:
    """Class and id words, without names that describe what the element contains."""
    names = (node.attrs.get("class", "") + " " + node.attrs.get("id", "")).split()
    # "with-sidebar" is a layout that HAS a sidebar: docs.docker.com's API reference index
    # sits in one, and scoring it as the sidebar left 19 words of the reference.
    kept = (name for name in names if not _CONTAINS.match(name))
    return re.sub(r"[-_]", " ", " ".join(kept))


def _boilerplate(
    node: Node, snapshot: PageSnapshot, in_content: bool = False, flow_rect: Rect | None = None
) -> bool:
    # Require multiple weak signals; semantic navigation alone is definitive.
    role = node.attrs.get("role", "")
    aside = node.tag == "aside" or role == "complementary"
    if aside:
        bounds = _aside_bounds(node)
        outside_flow = (
            bounds
            and flow_rect
            and (
                bounds.x >= flow_rect.x + flow_rect.width or bounds.x + bounds.width <= flow_rect.x
            )
        )
        if (
            not in_content
            or outside_flow
            or node.attrs.get("aria-label", "").strip().lower() == "advertisement"
        ):
            return True
    if node.tag in {"nav", "footer"} or role in _LANDMARKS - {"complementary"}:
        return True
    # Geometry scores containers, never a lone content link or table cell.
    if not aside and node.tag not in {"div", "section", "header", "ul", "ol", "form", "table"}:
        return False
    text = text_content(node).strip()
    if not text:
        return False
    anchors = [n for n in walk(node) if n.tag == "a"]
    links = sum(len(text_content(n)) for n in anchors)
    density = links / max(1, len(text))
    # A standalone download link is content, even near an edge (paper-usenix-raft).
    navigation_links = density > 0.6 and len(anchors) > 1
    score = (
        1.5 if navigation_links and not _document_resources(anchors, snapshot.final_url) else 0.0
    )
    hints = _hints(node)
    score += 1.5 if _HINT.search(hints.lower()) or _CONSENT.search(hints.lower()) else 0
    # Newsletter styling plus a fieldset identifies in-flow signup UI (news-verge-alphago).
    if "newsletter" in hints.lower().split() and any(n.tag == "fieldset" for n in walk(node)):
        score += 1.5
    positioned = node.styles.get("position") in {"fixed", "sticky"}
    score += 2 if positioned else 0
    # A short anchored label group is reply UI, not a thread reply (forum-blind-sd-tips).
    if positioned and len(text) < 80 and any(n.tag == "label" for n in walk(node)):
        score += 1.5
    box = node.rect
    peripheral = False
    # Content in a closed <details> has an empty box at the origin; that is no position.
    if box and (box.width > 0 or box.height > 0):
        # Narrow peripheral columns and short top/bottom bars are likely site chrome.
        width, height = snapshot.viewport
        peripheral = box.width < width * 0.25 and (box.x < width * 0.15 or box.x > width * 0.75)
        edge_bar = box.height < height * 0.15 and (
            box.y < 80 or box.y > snapshot.scroll_size[1] - 100
        )
        score += 1.5 if peripheral or edge_bar else 0
    # In-flow asides hold callouts and examples; links, fixed overlays and rails are chrome.
    if aside:
        return density > 0.6 or positioned or peripheral
    return score >= 3


def _principal_container(node: Node) -> Node | None:
    candidates = tuple(n for n in node.children if n.tag in {"article", "div", "section"})
    if not candidates:
        return None
    total = len(text_content(node))
    return next((n for n in candidates if total and len(text_content(n)) >= total * 0.55), None)


def _content_flow(node: Node, snapshot: PageSnapshot) -> bool:
    if node.tag == "article":
        return True
    # Legacy documentation often has a wide prose column without semantic landmarks.
    return (
        node.tag in {"div", "section"}
        and node.rect is not None
        and node.rect.width >= snapshot.viewport[0] * 0.45
        and any(
            child.tag in {"p", "dl"} and len(text_content(child)) >= 200 for child in node.children
        )
    )


# A diagram is an SVG large enough to read with several labels; icons and logos are not.
_DIAGRAM_MIN = (200.0, 100.0)
_DIAGRAM_LABELS = 3
_SVG_NON_RENDERING = {
    "#comment",
    "#text",
    "defs",
    "symbol",
    "title",
    "desc",
    "metadata",
    "style",
    "script",
}


def _drawn_text(node: Node) -> list[Node]:
    """Text nodes of an SVG, without stylesheets and scripts, which are not drawn."""
    if node.tag in {"style", "script"}:
        return []
    if node.tag == "#text":
        return [node]
    return [text for child in node.children for text in _drawn_text(child)]


def _diagram(node: Node) -> Node | None:
    """An inline SVG diagram kept as one line of its own labels, where it sits in the page."""
    if node.rect is None or node.rect.width < _DIAGRAM_MIN[0] or node.rect.height < _DIAGRAM_MIN[1]:
        return None
    # A publisher's icon sprite can have a layout box even when it only defines symbols.
    if all(child.tag in _SVG_NON_RENDERING for child in node.children):
        return None
    # Mermaid writes its theme into a <style> inside the SVG (FastAPI and GitLab docs).
    texts = [item for item in _drawn_text(node) if item.text.strip()]
    labels = list(dict.fromkeys(" ".join(item.text.split()) for item in texts))
    if len(labels) < _DIAGRAM_LABELS:
        return None
    line = "Diagram text: " + " · ".join(labels[:80])
    text = replace(texts[0], text=line, children=(), rect=texts[0].rect or node.rect)
    return replace(node, tag="p", attrs={}, children=(text,))


_HEADING_TAG = re.compile(r"h[1-6]")


def _disclosure(node: Node, heading: bool) -> bool:
    """A button that names the part of the page it shows and hides, as <summary> does.

    Its label is reading material when it is a heading's text (the accordion pattern,
    `<h4><button aria-expanded>Models</button></h4>`) or holds a link: Swagger UI writes each
    operation's method, path link and summary inside one (petstore.swagger.io). A bare label
    ("Newest", "Code", "Share", "English (US)") is a control and stays out.
    """
    if node.tag != "button" or "aria-expanded" not in node.attrs:
        return False
    # Bootstrap's accordion puts the heading inside the button: exploratorium.edu/visit's
    # "Museum Hours" and "Store Hours" were dropped, and the two "| Day | Hours |" tables
    # below them read as one place's hours (2026-11-26).
    return heading or any(
        (child.tag == "a" and child.attrs.get("href")) or _HEADING_TAG.fullmatch(child.tag)
        for child in walk(node)
    )


@dataclass(frozen=True, slots=True)
class _VisibleContext:
    panels: Panels | None = None
    reveal: bool = False
    deferred_layout: bool = False
    heading: bool = False
    in_link: bool = False
    in_cell: bool = False
    in_code: bool = False
    in_form: bool = False
    in_feedback_form: bool = False


def _visible_tree(  # noqa: PLR0911 - ordered visibility and inherited context
    node: Node, ctx: _VisibleContext = _VisibleContext()
) -> tuple[Node | None, int]:
    panel = ctx.panels is not None and id(node) in ctx.panels.bodies
    if ctx.panels is not None and panel:
        body = ctx.panels.bodies[id(node)]
        if body is None:
            return None, 1
        node = body
    reveal = (
        ctx.reveal
        or panel
        or (
            _details_rendered(node, deferred_layout=ctx.deferred_layout)
            if node.tag == "details"
            else _revealable(node)
        )
    )
    if (opened := weekday_rows(node)) is not None:
        # A week of hours showing only today's row keeps every day (schedule_rows.py).
        node, reveal = opened, True
    # Offscreen content-visibility:auto descendants have no boxes until Chrome paints them.
    deferred_layout = ctx.deferred_layout or node.styles.get("content-visibility") == "auto"
    heading = ctx.heading or re.fullmatch(r"h[1-6]", node.tag) is not None
    if node.tag == "svg":
        return _diagram(node), 1
    if ctx.in_cell and tooltip_label(node):
        node = replace(node, tag="span")
    schedule = schedule_label(node, ctx.in_link)
    # Math annotations and checkbox state carry meaning without their own layout boxes.
    semantic = node.tag in {"math", "semantics", "annotation", "input"}
    hidden = (
        node.styles.get("visibility") in {"hidden", "collapse"}
        or node.styles.get("display") == "none"
        or (node.styles.get("opacity") == "0" and not node.was_visible)
    )
    if node.tag == "textarea":
        laid_out = node.rect is not None or reveal or deferred_layout
        if (
            not (hidden and not reveal)
            and laid_out
            and is_code_textarea(node, in_form=ctx.in_form, in_code=ctx.in_code)
        ):
            return promote_textarea(node), 0
        return None, 1
    code_editable = is_code_contenteditable(node, in_form=ctx.in_form, in_code=ctx.in_code)
    if not code_editable and is_form_contenteditable(node, in_form=ctx.in_form):
        return None, 1
    keep_button = (not ctx.in_code and _disclosure(node, heading)) or schedule
    if (
        (node.tag in _DROP and not keep_button)
        or filtered_checkbox_row(node)
        or (node.tag == "input" and node.attrs.get("type") != "checkbox")
        or (hidden and not reveal and not semantic)
    ):
        return None, 1
    if not hidden and (value := display_value(node, schedule, in_link=ctx.in_link)):
        return value, 0
    skip_options = ctx.in_link or ctx.in_feedback_form
    if not hidden and (options := promote_option_groups(node, in_link=skip_options)):
        return options, 0
    feedback_form = ctx.in_feedback_form or (
        node.tag == "form" and any(c.tag == "textarea" for c in walk(node))
    )
    children, removed = _visible_children(
        with_option_groups(node, in_link=skip_options or feedback_form) if not hidden else node,
        _VisibleContext(
            panels=ctx.panels,
            reveal=reveal or semantic,
            deferred_layout=deferred_layout,
            heading=heading,
            in_link=ctx.in_link or node.tag == "a",
            in_cell=ctx.in_cell or is_cell(node),
            in_code=ctx.in_code or node.tag == "pre" or code_editable or is_editor_ancestor(node),
            in_form=ctx.in_form or is_ordinary_form(node),
            in_feedback_form=feedback_form,
        ),
        in_link=ctx.in_link,
    )
    if node.rect is None and not children and not reveal and not semantic and not deferred_layout:
        return None, removed + 1
    result = _with_children(node, children)
    if code_editable:
        return promote_contenteditable(result), removed
    if is_table(result):
        return (None, removed + 1) if empty_table(result) else (normalize_grid(result), removed)
    return normalize_div_table(result), removed


def _visible_children(
    node: Node, child_ctx: _VisibleContext, *, in_link: bool
) -> tuple[tuple[Node, ...], int]:
    children: list[Node] = []
    removed = 0
    # Open times written as a group of buttons are reading material (open_times.py, Resy).
    groups = open_time_groups(node, in_link)
    for child in node.children:
        if id(child) in groups:
            children.extend(time_items(groups[id(child)], child))
            continue
        kept, count = _visible_tree(child, child_ctx)
        removed += count
        if kept:
            children.append(kept)
    children = as_lists(node, children)
    unique = without_duplicate_prices(children)
    return tuple(unique), removed + len(children) - len(unique)


@dataclass(frozen=True, slots=True)
class _Flow:
    state: Literal["outside", "searching", "anchored"] = "outside"
    rect: Rect | None = None


def _reading_flow(node: Node, snapshot: PageSnapshot, flow: _Flow) -> tuple[_Flow, Node | None]:
    establishes_prose = _content_flow(node, snapshot)
    # Once prose is established, larger nested sections never revoke its callout context.
    if flow.state == "anchored" or establishes_prose:
        rect = node.rect if establishes_prose and node.rect else flow.rect
        return _Flow("anchored", rect), None
    if flow.state == "searching" or node.tag == "main" or node.attrs.get("role") == "main":
        principal = _principal_container(node)
        state: Literal["searching", "anchored"] = "searching" if principal else "anchored"
        return _Flow(state, node.rect or flow.rect), principal
    return flow, None


def _prune_chrome(
    node: Node, snapshot: PageSnapshot, table_aside: Node | None, flow: _Flow = _Flow()
) -> tuple[Node | None, int]:
    if node.attrs.get(CARD_LIST) == "true":
        return node, 0
    if node is not table_aside and _boilerplate(
        node, snapshot, flow.state == "anchored", flow.rect
    ):
        return None, 1
    flow, principal = _reading_flow(node, snapshot, flow)
    children: list[Node] = []
    removed = 0
    for child in node.children:
        child_flow = flow
        if principal is not None:
            child_flow = (
                _Flow("searching", child.rect or flow.rect) if child is principal else _Flow()
            )
        kept, count = _prune_chrome(child, snapshot, table_aside, child_flow)
        removed += count
        if kept:
            children.append(kept)
    return _with_children(node, tuple(children)), removed


def _separate(nodes: list[Node]) -> list[Node]:
    """The nodes that are not inside another of them."""
    inner = {id(item) for node in nodes for item in walk(node) if item is not node}
    return [node for node in nodes if id(node) not in inner]


def _select_main(root: Node) -> tuple[Node, float]:
    total = len(text_content(root).strip())
    if not total:
        return root, 0
    nodes = tuple(walk(root))
    candidates = [n for n in nodes if n.tag == "main" or n.attrs.get("role") == "main"]
    # Several separate main regions: none alone is the page's main content. digg.com marked
    # its story and the feed after it; the feed held 72% of the text and was read alone.
    if len(_separate([n for n in candidates if text_content(n).strip()])) > 1:
        candidates = []
    articles = [n for n in nodes if n.tag == "article"]
    if not candidates and len(articles) == 1:
        candidates = articles
    if not candidates:
        # Prefer a compact text container, but never at the expense of a comment thread.
        candidates = [n for n in nodes if n.tag in {"div", "section", "article"}]
        # Density alone can select comments and discard the question (forum-blind-sd-tips).
        candidates = [n for n in candidates if len(text_content(n).strip()) >= total * 0.9]
    candidates = [n for n in candidates if len(text_content(n).strip()) >= total * 0.55]
    if not candidates:
        return root, 0.5
    best = max(candidates, key=lambda n: len(text_content(n)) / max(1, sum(1 for _ in walk(n))))
    return with_adjacent_heading(root, best), len(text_content(best).strip()) / total


def _non_heading_text(node: Node) -> str:
    if re.fullmatch(r"h[1-6]", node.tag):
        return ""
    return node.text + "".join(_non_heading_text(child) for child in node.children)


def _deduplicate_details(
    node: Node, base: str, seen: frozenset[tuple[str, str, tuple[str, ...]]] = frozenset()
) -> tuple[Node | None, int, frozenset[tuple[str, str, tuple[str, ...]]]]:
    base = node.frame_url or base
    if node.tag == "details":
        text = text_content(node)
        links = tuple(
            n.attrs.get("href", n.attrs.get("src", ""))
            for n in walk(node)
            if "href" in n.attrs or "src" in n.attrs
        )
        key = (base, text, links)
        # Responsive FAQ layouts can contain identical desktop and mobile copies.
        if text and key in seen:
            return None, 1, seen
        seen = seen | {key}
    children = []
    removed = 0
    for child in node.children:
        kept, count, seen = _deduplicate_details(child, base, seen)
        removed += count
        if kept:
            children.append(kept)
    result = _with_children(node, tuple(children))
    # Removing duplicated FAQ answers can leave a responsive tab's heading by itself.
    if removed and node.attrs.get("role") == "tabpanel" and not _non_heading_text(result).strip():
        return None, removed + 1, seen
    return result, removed, seen


def _content(node: Node, base_url: str) -> ContentNode:
    # CSDN's keyword widget adds indentation around the original word; never trust a replacement.
    word = node.attrs.get("data-tit", "")
    if (
        "new-words-blog" in node.attrs.get("class", "").split()
        and word
        and text_content(node).strip() == word
    ):
        return Inline("#text", text=word)
    base_url = _base(node, node.frame_url) if node.frame_url else base_url
    attrs = dict(node.attrs)
    if node.rect:
        attrs["rendered-width"] = str(node.rect.width)
        attrs["rendered-height"] = str(node.rect.height)
    for key in ("href", "src"):
        if key in attrs:
            attrs[key] = clean_url(attrs[key], base_url) or ""
    node = as_heading(node) if node.tag == "p" else node
    cls = Block if node.tag in _BLOCKS else Inline
    # A code block can show its line breaks through layout alone (pydantic.dev docs).
    children = code_lines(node).children if node.tag == "pre" else node.children
    return cls(node.tag, node.text, tuple(_content(c, base_url) for c in children), attrs)


def _base(root: Node, url: str) -> str:
    pending = [root]
    while pending:
        node = pending.pop()
        if node is not root and node.frame_url:
            continue
        if node.tag == "base":
            return clean_url(node.attrs.get("href", ""), url) or url
        pending.extend(reversed(node.children))
    return url


def _links(root: Node, base: str) -> tuple[str, ...]:
    result: dict[str, None] = {}
    pending = [(root, base)]
    while pending:
        node, inherited = pending.pop()
        resolved_base = _base(node, node.frame_url) if node.frame_url else inherited
        if node.tag == "a":
            url = clean_url(node.attrs.get("href", ""), resolved_base)
            if url and url.startswith(("http://", "https://")):
                result[url] = None
        pending.extend((child, resolved_base) for child in reversed(node.children))
    return tuple(result)


_COUNT_HEADING = re.compile(
    r"\b(?:showing|found|total)\s+[\d,]+|\b[\d,]+\s+(?:events?|results?|matches|items?)\b",
    re.I,
)


_HEADING_KEEP_ANCESTOR = frozenset({"li", "td", "th", "dt", "dd", "summary", "a"})


def _heading_events(root: Node, *, include_images: bool) -> list[tuple[str, int, int, str, bool]]:
    events: list[tuple[str, int, int, str, bool]] = []

    def collect(node: Node, *, protected: bool = False) -> None:
        if node.tag == "#text":
            if node.text.strip():
                events.append(("content", 0, 0, "", False))
            return
        if _HEADING_TAG.fullmatch(node.tag):
            title = " ".join(text_content(node).split())
            if protected and title:
                events.append(("content", 0, 0, "", False))
            else:
                events.append(("heading", int(node.tag[1]), id(node), title, protected))
            return
        if node.tag in {"pre", "table", "math", "input"}:
            events.append(("content", 0, 0, "", False))
            return
        if node.tag == "img":
            alt = node.attrs.get("alt", "").strip()
            if (
                include_images
                or len(alt.split()) >= 3
                or (alt and node.rect and node.rect.width >= 200 and node.rect.height >= 100)
            ):
                events.append(("content", 0, 0, "", False))
            return
        if node.tag == "hr":
            return
        keep = protected or node.tag in _HEADING_KEEP_ANCESTOR
        for child in node.children:
            collect(child, protected=keep)

    collect(root)
    return events


def _prune_empty_headings(root: Node, *, include_images: bool) -> Node:
    """Drop section headings (h2-h6) with no content beneath them before the next peer heading."""
    events = _heading_events(root, include_images=include_images)
    dropped: set[int] = set()
    changed = True
    while changed:
        changed = False
        active = [ev for ev in events if ev[0] != "heading" or ev[2] not in dropped]
        for i, (kind, level, ident, title, protected) in enumerate(active):
            if kind != "heading":
                continue
            if not title:
                dropped.add(ident)
                changed = True
                continue
            if level < 2 or protected or _COUNT_HEADING.search(title):
                continue
            has_content = False
            kicker = False
            for n_kind, n_level, _, _, _ in active[i + 1 :]:
                if n_kind == "content":
                    has_content = True
                    break
                if n_level == 1:
                    kicker = True
                    break
                if n_level <= level:
                    break
            if not has_content and not kicker:
                dropped.add(ident)
                changed = True
    if not dropped:
        return root

    def strip(node: Node) -> Node | None:
        if id(node) in dropped:
            return None
        children = tuple(c for child in node.children if (c := strip(child)) is not None)
        return _with_children(node, children)

    return strip(root) or root


def distill(
    snapshot: PageSnapshot,
    mode: Mode = "main",
    *,
    include_images: bool = False,
    include_selections: bool = True,
) -> DistillResult:
    base = _base(snapshot.root, snapshot.final_url)
    links = _links(snapshot.root, base)
    # Choose content only after hidden and noncontent subtrees have been removed.
    panels = reading_panels(snapshot.root)
    root, removed = _visible_tree(snapshot.root, _VisibleContext(panels=panels))
    root = root or Node("body")
    summary = citation_summary(root) if mode == "main" else None
    root = bind_result_cards(root, base, include_images)
    appended = 0
    if mode == "main":
        # Stories an infinite scroll appended below the page asked for (news-techcrunch-k8s).
        root, appended = prune_appended_pages(root)
        removed += appended
        pruned, count = _prune_chrome(root, snapshot, table_landmark(root))
        root, removed = pruned or Node("body"), removed + count
        unique, count, _ = _deduplicate_details(root, base)
        root, removed = unique or Node("body"), removed + count
        root, count = prune_story_lists(root, snapshot, base)
        removed += count
        root, count = prune_side_lists(root, snapshot, base)
        removed += count
    selected, confidence = _select_main(root) if mode == "main" else (root, 1.0)
    omitted_product_cards = 0
    if mode == "main":
        selected, count = prune_article_chrome(selected, snapshot, base)
        removed += count
        selected, count = prune_gallery_captions(selected)
        removed += count
        selected, count = prune_article_tail(selected, snapshot)
        removed += count
        grids = reorder_and_cap_product_grids(selected, snapshot, base)
        selected = grids.root
        omitted_product_cards = grids.omitted_cards
        if summary is not None and citation_summary(selected) is None:
            selected = replace(selected, children=(*selected.children, summary))
    before = sum(len(n.text) for n in walk(snapshot.root) if n.rect is not None)
    remaining = len(text_content(selected))
    warnings: tuple[str, ...] = (
        ("distill_low_confidence",) if before and remaining < before * 0.25 else ()
    )
    if notice := panels.warning():
        warnings += (notice,)
    if include_selections:
        selected = with_selected_state(snapshot, selected)
    selected = normalize_code_blocks(selected)
    selected = normalize_key_value_rows(selected)
    selected = _prune_empty_headings(selected, include_images=include_images)
    return DistillResult(
        ContentTree(_content(spaced(selected), base), base, snapshot.diagrams),
        confidence,
        removed,
        warnings,
        links,
        appended,
        omitted_product_cards,
    )
