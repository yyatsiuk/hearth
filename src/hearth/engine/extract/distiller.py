"""Recall-first extraction using semantics, visibility, layout and link density."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from hearth.engine.content import Block, ContentNode, ContentTree, Inline
from hearth.engine.extract.appended_pages import prune_appended_pages
from hearth.engine.extract.article_body import site_names
from hearth.engine.extract.article_chrome import prune_article_chrome
from hearth.engine.extract.article_tail import prune_article_tail
from hearth.engine.extract.button_dates import dated_button, is_picker
from hearth.engine.extract.code.blocks import normalize_code_blocks
from hearth.engine.extract.code.fields import (
    is_code_contenteditable,
    is_code_textarea,
    is_editor_ancestor,
    is_form_contenteditable,
    is_ordinary_form,
    promote_contenteditable,
    promote_textarea,
)
from hearth.engine.extract.code.lines import code_lines
from hearth.engine.extract.collapsed_panels import Panels, is_furniture, reading_panels
from hearth.engine.extract.content_buttons import content_button
from hearth.engine.extract.drawn_math import drawn_formulas
from hearth.engine.extract.drawn_tables import (
    cell_button,
    citation_summary,
    empty_table,
    filtered_checkbox_row,
    is_cell,
    is_table,
    normalize_div_table,
    normalize_grid,
)
from hearth.engine.extract.duplicate_blocks import deduplicate_blocks
from hearth.engine.extract.edge_tables import has_column_headings, text_beside
from hearth.engine.extract.fact_boxes import holds_facts
from hearth.engine.extract.gallery_captions import prune_gallery_captions
from hearth.engine.extract.inline_text import spaced
from hearth.engine.extract.key_value_rows import normalize_key_value_rows
from hearth.engine.extract.main_table import table_landmark
from hearth.engine.extract.markdown_headings import clean_block_controls, document_page
from hearth.engine.extract.odometer import reel_value
from hearth.engine.extract.outside_main import with_outside_prose, with_page_head
from hearth.engine.extract.page_chrome import prune_page_chrome
from hearth.engine.extract.page_controls import prune_page_controls
from hearth.engine.extract.page_share import shown_chars, story_kept
from hearth.engine.extract.place.open_times import as_lists, open_time_groups, time_items
from hearth.engine.extract.place.schedule_rows import weekday_rows
from hearth.engine.extract.product.grids import product_identity, reorder_and_cap_product_grids
from hearth.engine.extract.product.options import explicit_option_group, with_option_groups
from hearth.engine.extract.product.price import without_duplicate_prices
from hearth.engine.extract.product.sections import prune_empty_product_sections
from hearth.engine.extract.product.summaries import place_product_summaries
from hearth.engine.extract.promoted_links import prune_promoted_links
from hearth.engine.extract.repeated_blocks import Repeats, drop_repeated_blocks
from hearth.engine.extract.result_cards import (
    CARD_LIST,
    bind_result_cards,
    display_value,
    schedule_label,
)
from hearth.engine.extract.selection.selected import with_selected_state
from hearth.engine.extract.side_lists import prune_side_lists
from hearth.engine.extract.statute_headings import as_heading, with_adjacent_heading
from hearth.engine.extract.story_lists import prune_story_lists
from hearth.engine.extract.text_leaf import (
    bare_text,
    hidden_by_style,
    only_text,
    shown_texts,
    text_shows,
)
from hearth.engine.extract.time_dates import with_stated_days
from hearth.engine.extract.widget_chrome import orphan_control_label
from hearth.engine.snapshot.collapsed_tables import collapsed_table, opened_table
from hearth.engine.snapshot.dom import revealable, text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, subtree_stats, walk
from hearth.models import Mode
from hearth.text.links import clean_url, link_cleaner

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
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# "Basin 8.0+", "Basin 8.0-12.0": what a documented thing runs on.
_RUNS_ON = re.compile(r"[^\W\d][\w .]* \d+(?:\.\d+)+ ?(?:\+|[-\u2013] ?\d+(?:\.\d+)+)")
# A title and the lines under it are no longer than this; more is the text itself.
_TITLE_BLOCK_MAX = 400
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
    # Words of the copies left out, and of equal neighbours kept (repeated_blocks.Repeats).
    dropped_words: int = 0
    series_words: int = 0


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


def _hints(named: str) -> str:
    """The words of a class and an id, without names that describe what the element contains."""
    names = named.split()
    # "with-sidebar" is a layout that HAS a sidebar: docs.docker.com's API reference index
    # sits in one, and scoring it as the sidebar left 19 words of the reference.
    kept = (name for name in names if not _CONTAINS.match(name))
    return re.sub(r"[-_]", " ", " ".join(kept))


def _named_chrome(node: Node) -> bool:
    """Whether a class or id calls the element a share row, a consent panel, a sidebar..."""

    def says(named: str) -> bool:
        hints = _hints(named).lower()
        return bool(_HINT.search(hints) or _CONSENT.search(hints))

    named = f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}"
    # Almost no element has such a name, so whether it is a method's own is asked after it.
    return says(named) and says(site_names(node, named))


def _holds_main(node: Node) -> bool:
    return any(
        n.tag == "main" or n.attrs.get("role") == "main" for n in walk(node) if n is not node
    )


class _Around(NamedTuple):
    """What holds a node, for the rules that ask where on the page it stands."""

    # The lowest edge of the boxes that hold it.
    bottom: float = 0
    main: bool = False
    heading: bool = False
    parent: Node | None = None
    # The characters of text on the whole page.
    page: int = 0
    # The size of the screen, and whether the node is inside a board that scrolls sideways.
    screen: tuple[float, float] = (0, 0)
    board: bool = False

    def inside(self, node: Node) -> "_Around":
        box = node.rect
        return _Around(
            max(self.bottom, box.y + box.height) if box else self.bottom,
            self.main or node.tag == "main" or node.attrs.get("role") == "main",
            self.heading or node.tag in _HEADING_TAGS,
            node,
            self.page,
            self.screen,
            self.board or _board(node, self.screen),
        )


_COLUMNS = 3


def _board(node: Node, screen: tuple[float, float]) -> bool:
    """Three or more equal columns that go on past the edge of the screen, one half its height.

    A strip of product cards also goes on past it, but its cards are low.
    """
    boxes = [(c.tag, c.rect) for c in node.children if c.rect and c.rect.width and c.tag[0] != "#"]
    if len(boxes) < _COLUMNS or max(box.height for _, box in boxes) < screen[1] / 2:
        return False
    tag, first = boxes[0]
    right = first.x
    for other, box in boxes:
        if other != tag or abs(box.width - first.width) > 1 or box.y != first.y or box.x < right:
            return False
        right = box.x + box.width
    return right > screen[0]


_NOWHERE = _Around()


def _under_title(node: Node, around: _Around) -> bool:
    """An aside right under the title of the main region that lists the versions a thing runs on.

    Any other aside there can be a promotion, a sign-up box or a cookie banner.
    """
    if not around.main or around.parent is None or subtree_stats(node).anchors:
        return False
    pieces = [text for item in walk(node) if (text := item.text.strip())]
    if sum(bool(_RUNS_ON.fullmatch(piece)) for piece in pieces) * 2 <= len(pieces):
        return False
    children = around.parent.children
    at = next((i for i, child in enumerate(children) if child is node), 0)
    if sum(subtree_stats(child).stripped for child in children[:at]) > _TITLE_BLOCK_MAX:
        return False
    return any(item.tag == "h1" for child in children[:at] for item in walk(child))


# The longest notice about cookies: a longer pinned box can be the page's own text.
_NOTICE_MAX = 2_000


def _cookie_notice(node: Node, shown: int) -> bool:
    """Whether a pinned box is a notice about cookies, in any language and under any name.

    Its paragraph looks like an article beside the lists of an index, and those lists then went
    as further reading (a government site's index of papers).
    """
    return (
        shown <= _NOTICE_MAX
        and not any(n.tag in {"h1", "main", "article"} for n in walk(node))
        and "cookie" in text_content(node).lower()
    )


_CELL_HEIGHT = 100


def _frozen_cell(node: Node, around: _Around) -> bool:
    """One of three or more equally high boxes of a low row: a column kept in sight.

    A league table keeps its clubs in place while the scores scroll; without this the clubs
    were dropped as a menu, and the scores stood there without a name.
    """
    box = node.rect if node.styles.get("position") == "sticky" else None
    if around.parent is None or box is None or not 0 < box.height <= _CELL_HEIGHT:
        return False
    beside = [c.rect for c in around.parent.children if c.rect and c.tag[0] != "#"]
    alike = [r for r in beside if abs(r.y - box.y) <= 1 and abs(r.height - box.height) <= 1]
    return len(alike) >= _COLUMNS


def _boilerplate(
    node: Node,
    snapshot: PageSnapshot,
    in_content: bool = False,
    flow_rect: Rect | None = None,
    around: _Around = _NOWHERE,
) -> bool:
    # Require multiple weak signals; semantic navigation alone is definitive.
    role = node.attrs.get("role", "")
    # A main region cannot sit inside a complementary one: an aside left open around the
    # page is a wrapper, and removing it removed the whole page (an article behind a banner).
    aside = (node.tag == "aside" or role == "complementary") and not _holds_main(node)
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
            not (in_content or _under_title(node, around))
            or outside_flow
            or node.attrs.get("aria-label", "").strip().lower() == "advertisement"
        ):
            return True
    if node.tag in {"nav", "footer"} or role in _LANDMARKS - {"complementary"}:
        return True
    # Geometry scores containers, never a lone content link or table cell.
    if not aside and node.tag not in {"div", "section", "header", "ul", "ol", "form", "table"}:
        return False
    counts = subtree_stats(node)
    shown = counts.stripped
    positioned = node.styles.get("position") in {"fixed", "sticky"}
    # A box with nearly all of the page's text is the page, whatever its name and place: a map
    # site keeps its text in a panel called "sidebar", and dropping that left an empty reading.
    whole = not positioned and shown * 10 >= around.page * 9
    if not shown or whole or _frozen_cell(node, around):
        return False
    density = counts.anchor_chars / shown
    # A standalone download link is content, even near an edge (paper-usenix-raft).
    score = 0.0
    if density > 0.6 and counts.anchors > 1:
        anchors = [n for n in walk(node) if n.tag == "a"]
        if not _document_resources(anchors, snapshot.final_url):
            score = 1.5
    score += 1.5 if _named_chrome(node) else 0
    # Newsletter styling plus a fieldset identifies in-flow signup UI (news-verge-alphago).
    named = f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}"
    if "newsletter" in _hints(named).lower().split() and any(
        n.tag == "fieldset" for n in walk(node)
    ):
        score += 1.5
    score += 2 if positioned else 0
    # A short anchored label group is reply UI, not a thread reply (forum-blind-sd-tips).
    if positioned and shown < 80 and any(n.tag == "label" for n in walk(node)):
        score += 1.5
    score += 1.5 if positioned and _cookie_notice(node, shown) else 0
    box = node.rect
    peripheral = False
    # Content in a closed <details> has an empty box at the origin; that is no position.
    # A box inside a heading is a part of it, wherever on its line it stands.
    if box and (box.width > 0 or box.height > 0) and not around.heading:
        # Narrow peripheral columns and short top/bottom bars are likely site chrome.
        width, height = snapshot.viewport
        # A column of a board that scrolls sideways stands at an edge by chance (trello.com).
        narrow = box.width < width * 0.25 and not around.board
        peripheral = narrow and (box.x < width * 0.15 or box.x > width * 0.75)
        edge_bar = box.height < height * 0.15 and (
            box.y < 80 or box.y > max(snapshot.scroll_size[1], around.bottom) - 100
        )
        if node.tag == "table" and score == 1.5:  # the position would decide
            peripheral = peripheral and text_beside(node, snapshot.root)
            edge_bar = edge_bar and not has_column_headings(node)
        score += 1.5 if peripheral or edge_bar else 0
    # In-flow asides hold callouts and examples; links, fixed overlays and rails are chrome.
    if aside:
        return density > 0.6 or positioned or peripheral
    return score >= 3 and (positioned or not holds_facts(node))


def _principal_container(node: Node) -> Node | None:
    candidates = tuple(n for n in node.children if n.tag in {"article", "div", "section"})
    if not candidates:
        return None
    total = subtree_stats(node).chars
    return next((n for n in candidates if total and subtree_stats(n).chars >= total * 0.55), None)


def _content_flow(node: Node, snapshot: PageSnapshot) -> bool:
    if node.tag == "article":
        return True
    # Legacy documentation often has a wide prose column without semantic landmarks.
    return (
        node.tag in {"div", "section"}
        and node.rect is not None
        and node.rect.width >= snapshot.viewport[0] * 0.45
        and any(
            child.tag in {"p", "dl"} and subtree_stats(child).chars >= 200
            for child in node.children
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


def _disclosure(node: Node, heading: bool, title: bool) -> bool:
    """A button that names the part of the page it shows and hides, as <summary> does.

    Its label is reading material when it is a heading's text (the accordion pattern,
    `<h4><button aria-expanded>Models</button></h4>`) or holds a link: Swagger UI writes each
    operation's method, path link and summary inside one (petstore.swagger.io). A bare label
    ("Newest", "Code", "Share", "English (US)") is a control and stays out.
    """
    if node.tag != "button":
        return False
    if "aria-expanded" not in node.attrs:
        return title
    # Bootstrap's accordion puts the heading inside the button: exploratorium.edu/visit's
    # "Museum Hours" and "Store Hours" were dropped, and the two "| Day | Hours |" tables
    # below them read as one place's hours (2026-11-26).
    return heading or any(
        (child.tag == "a" and child.attrs.get("href")) or child.tag in _HEADING_TAGS
        for child in walk(node)
    )


# "Collapse comment: ..." says what the button does, not what the part below is called.
_CONTROL_VERBS = frozenset({"collapse", "expand", "hide", "show", "toggle"})


def _button_title(heading: Node) -> bool:
    """Whether all the text of a heading stands in one button: dropping it loses the title."""
    buttons = [n for n in walk(heading) if n.tag == "button"]
    if len(buttons) != 1 or buttons[0].attrs.get("aria-haspopup", "false") != "false":
        return False
    title = text_content(buttons[0]).split()
    return (
        bool(title)
        and title[0].casefold() not in _CONTROL_VERBS
        and title == text_content(heading).split()
    )


class _VisibleContext(NamedTuple):  # built once per element: tuple construction is cheap
    panels: Panels | None = None
    reveal: bool = False
    # Inside navigation, a menu, a dialog or a consent panel: its closed tables stay closed.
    furniture: bool = False
    deferred_layout: bool = False
    heading: bool = False
    # In a heading whose whole text stands in one button (a list's name on a Trello board).
    title: bool = False
    in_link: bool = False
    in_cell: bool = False
    in_code: bool = False
    in_picker: bool = False
    in_form: bool = False
    in_feedback_form: bool = False
    product: bool = False
    include_images: bool = False
    trim_labels: bool = False


def _opening(node: Node, ctx: _VisibleContext, panel: bool, furniture: bool) -> tuple[Node, bool]:
    """Whether `node` is read with its hidden content, and the node to read."""
    if ctx.reveal or panel:
        return node, True
    if node.tag == "details":
        return node, _details_rendered(node, deferred_layout=ctx.deferred_layout)
    if node.tag == "table":
        # Rows behind a visible "show" control, outside navigation (collapsed_tables.py).
        if not furniture and (opened := opened_table(node)):
            return opened, True
        return node, revealable(node) and not (furniture and collapsed_table(node))
    return node, revealable(node)


_ROOT_CONTEXT = _VisibleContext()


def _child_context(  # noqa: PLR0913 - what one node hands down to its children
    node: Node,
    ctx: _VisibleContext,
    *,
    reveal: bool,
    furniture: bool,
    deferred_layout: bool,
    heading: bool,
    code: bool,
    feedback_form: bool,
) -> _VisibleContext:
    return _VisibleContext(
        panels=ctx.panels,
        reveal=reveal,
        furniture=furniture,
        deferred_layout=deferred_layout,
        heading=heading,
        title=ctx.title or (node.tag in _HEADING_TAGS and _button_title(node)),
        in_link=ctx.in_link or node.tag == "a",
        in_cell=ctx.in_cell or is_cell(node),
        in_code=ctx.in_code or node.tag == "pre" or code or is_editor_ancestor(node),
        in_picker=ctx.in_picker or is_picker(node),
        in_form=ctx.in_form or is_ordinary_form(node),
        in_feedback_form=feedback_form,
        product=ctx.product,
        include_images=ctx.include_images,
        trim_labels=ctx.trim_labels,
    )


def _visible_tree(  # noqa: PLR0911, PLR0912 - ordered visibility and inherited context
    node: Node, ctx: _VisibleContext = _ROOT_CONTEXT
) -> tuple[Node | None, int]:
    panel = ctx.panels is not None and id(node) in ctx.panels.bodies
    if ctx.panels is not None and panel:
        body = ctx.panels.bodies[id(node)]
        if body is None:
            return None, 1
        node = body
    if bare_text(node):
        kept = text_shows(node, reveal=ctx.reveal or panel, deferred_layout=ctx.deferred_layout)
        return (node, 0) if kept else (None, 1)
    furniture = ctx.furniture or is_furniture(node)
    node, reveal = _opening(node, ctx, panel, furniture)
    if (opened := weekday_rows(node)) is not None:
        # A week of hours showing only today's row keeps every day (schedule_rows.py).
        node, reveal = opened, True
    # Offscreen content-visibility:auto descendants have no boxes until Chrome paints them.
    deferred_layout = ctx.deferred_layout or node.styles.get("content-visibility") == "auto"
    heading = ctx.heading or node.tag in _HEADING_TAGS
    if node.tag == "svg":
        return _diagram(node), 1
    # Data cells can put their value inside a button that also opens a definition.
    if node.tag == "button" and (ctx.in_cell or is_cell(node)):
        node = cell_button(node)
    card = content_button(
        node, blocked=ctx.in_code or ctx.in_picker or ctx.in_feedback_form or furniture
    )
    if card is node:
        node = dated_button(node, blocked=ctx.in_picker or ctx.in_code)
    elif not schedule_label(node, ctx.in_link):
        # A card with a price and a departure keeps its whole label below, as a fare does.
        node = card
    schedule = schedule_label(node, ctx.in_link)
    # Math annotations and checkbox state carry meaning without their own layout boxes.
    semantic = node.tag in {"math", "semantics", "annotation", "input"}
    hidden = hidden_by_style(node)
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
    keep_button = (not ctx.in_code and _disclosure(node, heading, ctx.title)) or schedule
    if (
        (node.tag in _DROP and not keep_button)
        or filtered_checkbox_row(node)
        or (node.tag == "input" and node.attrs.get("type") != "checkbox")
        or (hidden and not reveal and not semantic)
    ):
        return None, 1
    if not hidden and (
        value := display_value(node, schedule, in_link=ctx.in_link) or reel_value(node)
    ):
        return value, 0
    skip_options = ctx.in_link or ctx.in_feedback_form
    if not (hidden or skip_options) and (
        options := explicit_option_group(node, include_images=ctx.include_images)
    ):
        return options, 0
    feedback_form = ctx.in_feedback_form or (
        node.tag == "form" and any(c.tag == "textarea" for c in walk(node))
    )
    subject = (
        with_option_groups(node, include_images=ctx.include_images)
        if ctx.product and not (skip_options or feedback_form or hidden)
        else node
    )
    subject, moved = drawn_formulas(subject)
    if only_text(subject, ctx.panels.bodies if ctx.panels else {}):
        # Half of all elements: nothing to inherit, group or label (text_leaf.py).
        children = shown_texts(subject, reveal=reveal or semantic, deferred_layout=deferred_layout)
        removed = len(subject.children) - len(children)
    else:
        inner = _child_context(
            node,
            ctx,
            reveal=reveal or semantic,
            furniture=furniture,
            deferred_layout=deferred_layout,
            heading=heading,
            code=code_editable,
            feedback_form=feedback_form,
        )
        children, removed = _visible_children(subject, inner, in_link=ctx.in_link)
        removed += moved
    if node.rect is None and not children and not reveal and not semantic and not deferred_layout:
        return None, removed + 1
    result = with_children(node, children)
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
    label = orphan_control_label(node) if child_ctx.trim_labels else None
    for child in node.children:
        if child is label:
            removed += 1
            continue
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
    node: Node,
    snapshot: PageSnapshot,
    table_aside: Node | None,
    flow: _Flow = _Flow(),
    around: _Around = _NOWHERE,
) -> tuple[Node | None, int]:
    if bare_text(node) or node.attrs.get(CARD_LIST) == "true":
        return node, 0
    if not around.page:
        around = around._replace(page=subtree_stats(node).stripped, screen=snapshot.viewport)
    if node is not table_aside and _boilerplate(
        node, snapshot, flow.state == "anchored", flow.rect, around
    ):
        return None, 1
    flow, principal = _reading_flow(node, snapshot, flow)
    around = around.inside(node)
    children: list[Node] = []
    removed = 0
    for child in node.children:
        child_flow = flow
        if principal is not None:
            child_flow = (
                _Flow("searching", child.rect or flow.rect) if child is principal else _Flow()
            )
        kept, count = _prune_chrome(child, snapshot, table_aside, child_flow, around)
        removed += count
        if kept:
            children.append(kept)
    return with_children(node, tuple(children)), removed


def _separate(nodes: list[Node]) -> list[Node]:
    """The nodes that are not inside another of them."""
    inner = {id(item) for node in nodes for item in walk(node) if item is not node}
    return [node for node in nodes if id(node) not in inner]


def _select_main(root: Node, url: str) -> tuple[Node, float]:
    total = subtree_stats(root).stripped
    if not total:
        return root, 0
    nodes = tuple(walk(root))
    candidates = [n for n in nodes if n.tag == "main" or n.attrs.get("role") == "main"]
    # Several separate main regions: none alone is the page's main content. digg.com marked
    # its story and the feed after it; the feed held 72% of the text and was read alone.
    if len(_separate([n for n in candidates if subtree_stats(n).stripped])) > 1:
        candidates = []
    declared = bool(candidates)
    articles = [n for n in nodes if n.tag == "article"]
    if not candidates and len(articles) == 1:
        candidates = articles
    if not candidates:
        # Prefer a compact text container, but never at the expense of a comment thread.
        candidates = [n for n in nodes if n.tag in {"div", "section", "article"}]
        # Density alone can select comments and discard the question (forum-blind-sd-tips).
        candidates = [n for n in candidates if subtree_stats(n).stripped >= total * 0.9]
    candidates = [n for n in candidates if subtree_stats(n).stripped >= total * 0.55]
    if not candidates:
        return root, 0.5
    best = max(candidates, key=lambda n: subtree_stats(n).chars / subtree_stats(n).nodes)
    selected = with_adjacent_heading(root, best)
    if selected is best and not declared:
        selected = with_page_head(root, best, url)
    return with_outside_prose(root, best, selected), subtree_stats(best).stripped / total


def _non_heading_text(node: Node) -> str:
    if re.fullmatch(r"h[1-6]", node.tag):
        return ""
    return node.text + "".join(_non_heading_text(child) for child in node.children)


def _deduplicate_details(
    node: Node, base: str, seen: frozenset[tuple[str, str, tuple[str, ...]]] = frozenset()
) -> tuple[Node | None, int, frozenset[tuple[str, str, tuple[str, ...]]]]:
    if bare_text(node):
        return node, 0, seen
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
    result = with_children(node, tuple(children))
    # Removing duplicated FAQ answers can leave a responsive tab's heading by itself.
    if removed and node.attrs.get("role") == "tabpanel" and not _non_heading_text(result).strip():
        return None, removed + 1, seen
    return result, removed, seen


def _text_content(node: Node) -> Inline:
    """`_content` for a bare text node: only its box is carried over."""
    if (rect := node.rect) is None:
        return Inline("#text", node.text)
    size = {"rendered-width": str(rect.width), "rendered-height": str(rect.height)}
    return Inline("#text", node.text, (), size)


def _content(
    node: Node, base_url: str, page_url: str, clean: Callable[[str, str], str | None]
) -> ContentNode:
    if bare_text(node) and not node.frame_url:
        return _text_content(node)
    # CSDN's keyword widget adds indentation around the original word; never trust a replacement.
    word = node.attrs.get("data-tit", "")
    if (
        "new-words-blog" in node.attrs.get("class", "").split()
        and word
        and text_content(node).strip() == word
    ):
        return Inline("#text", text=word)
    base_url = _base(node, node.frame_url) if node.frame_url else base_url
    if node.frame_url:
        page_url = document_page(node.frame_url)
    attrs = dict(node.attrs)
    if node.rect:
        attrs["rendered-width"] = str(node.rect.width)
        attrs["rendered-height"] = str(node.rect.height)
    for key in ("href", "src"):
        if key in attrs:
            raw = attrs[key]
            cleaned = clean(raw, base_url) or ""
            # Keep an authored empty fragment distinct from a link to the whole page.
            if key == "href" and cleaned and raw.rstrip().endswith("#") and "#" not in cleaned:
                cleaned += "#"
            attrs[key] = cleaned
    node = as_heading(node) if node.tag == "p" else node
    cls = Block if node.tag in _BLOCKS else Inline
    # A code block can show its line breaks through layout alone (pydantic.dev docs).
    children = code_lines(node).children if node.tag == "pre" else node.children
    inner = tuple(_content(c, base_url, page_url, clean) for c in children)
    content = cls(node.tag, node.text, inner, attrs)
    return clean_block_controls(content, base_url, page_url)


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


def _links(root: Node, base: str, clean: Callable[[str, str], str | None]) -> tuple[str, ...]:
    result: dict[str, None] = {}
    pending = [(root, base)]
    while pending:
        node, inherited = pending.pop()
        resolved_base = _base(node, node.frame_url) if node.frame_url else inherited
        if node.tag == "a":
            url = clean(node.attrs.get("href", ""), resolved_base)
            if url and url.startswith(("http://", "https://")):
                result[url] = None
        # A leaf that is no link has nothing to add.
        pending.extend(
            (child, resolved_base)
            for child in node.children[::-1]
            if child.children or child.tag == "a"
        )
    return tuple(result)


def _normalized(selected: Node, mode: Mode, *, product: bool) -> Repeats:
    selected = normalize_code_blocks(selected)
    if mode != "main":
        return Repeats(normalize_key_value_rows(selected, product=False), 0, 0, 0)
    selected, removed = prune_page_controls(selected)
    # After code is recognised, so a repeated line of code is never taken for a copy.
    unique = drop_repeated_blocks(selected)
    rows = normalize_key_value_rows(unique.root, product=product)
    return replace(unique, root=rows, blocks=unique.blocks + removed)


def _prune_after_story(selected: Node, snapshot: PageSnapshot) -> tuple[Node, int]:
    """What a page puts after its story: the article's tail, then blocks of paid links."""
    selected, tail = prune_article_tail(selected, snapshot)
    selected, paid = prune_promoted_links(selected, snapshot.final_url)
    return selected, tail + paid


def distill(
    snapshot: PageSnapshot,
    mode: Mode = "main",
    *,
    include_images: bool = False,
    include_selections: bool = True,
) -> DistillResult:
    base = _base(snapshot.root, snapshot.final_url)
    # The same links are resolved again below, in the text that is kept.
    links = _links(snapshot.root, base, clean := link_cleaner())
    # Choose content only after hidden and noncontent subtrees have been removed.
    product = product_identity(snapshot)
    panels = reading_panels(
        snapshot.root,
        base=base,
        page=snapshot.final_url,
        include_images=include_images,
        product=bool(product),
    )
    root, removed = _visible_tree(
        snapshot.root,
        _VisibleContext(
            panels=panels,
            product=product is not None,
            include_images=include_images,
            trim_labels=mode == "main",
        ),
    )
    root = root or Node("body")
    shown = root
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
    selected, confidence = _select_main(root, snapshot.final_url) if mode == "main" else (root, 1.0)
    empty_sections: tuple[str, ...] = ()
    if mode == "main":
        selected, count = prune_page_chrome(selected, snapshot)
        removed += count
        selected, count = prune_article_chrome(selected, snapshot, base)
        removed += count
        selected, count = prune_gallery_captions(selected)
        removed += count
        selected, count = _prune_after_story(selected, snapshot)
        removed += count
        if product:
            selected, empty_sections = prune_empty_product_sections(selected)
            selected, count = deduplicate_blocks(selected)
            selected = place_product_summaries(selected)
            removed += count
            selected = reorder_and_cap_product_grids(selected, base, declared=product == "metadata")
        if summary is not None and citation_summary(selected) is None:
            selected = replace(selected, children=(*selected.children, summary))
    before = shown_chars(snapshot.root, boxed=True)
    remaining = shown_chars(selected)
    warnings: tuple[str, ...] = (
        ("distill_low_confidence",)
        if before and remaining < before * 0.25 and not story_kept(shown, selected)
        else ()
    )
    warnings += panels.tab_warnings
    if notice := panels.warning(empty_sections):
        warnings += (notice,)
    if include_selections:
        selected = with_selected_state(snapshot, selected)
    repeats = _normalized(selected, mode, product=bool(product))
    page = document_page(snapshot.final_url)
    return DistillResult(
        ContentTree(
            _content(with_stated_days(spaced(repeats.root)), base, page, clean),
            base,
            snapshot.diagrams,
        ),
        confidence,
        removed + repeats.blocks,
        warnings,
        links,
        appended,
        repeats.dropped_words,
        repeats.series_words,
    )
