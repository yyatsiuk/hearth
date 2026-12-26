"""Find reading material that a visible disclosure or a group of headed tabs identifies."""

import re
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass, replace

from hearth.engine.content import HIDDEN_STYLE
from hearth.engine.extract.page_completeness import INCOMPLETE, promises_text
from hearth.engine.extract.product.disclosures import collapsed_product_table, visible_tab_section
from hearth.engine.extract.product.options import explicit_option_group
from hearth.engine.extract.selection.controls import visible
from hearth.engine.extract.served_tabs import served_tabs
from hearth.engine.extract.text_leaf import bare_text
from hearth.engine.extract.unread_tabs import tab_promises_text, tab_warnings
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, walk

_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_CHROME = {
    "nav",
    "header",
    "footer",
    "aside",
    "dialog",
    "form",
    "menu",
    "head",
    "template",
    "script",
    "style",
    "noscript",
    "svg",
    "#comment",
}
_ROLES = {
    "navigation",
    "menu",
    "menubar",
    "dialog",
    "alertdialog",
    "search",
    "listbox",
    "toolbar",
    "banner",
    "contentinfo",
    "complementary",
}
# Older tab widgets mark a collection and each pane with tab classes, without ARIA IDs.
_TAB = re.compile(r"(?:^|[\s_-])tab(?!le)", re.I)
_SR_ONLY = {"sr-only", "visually-hidden", "screen-reader-only", "screen-reader-text"}
_SKIPPED = {"input", "button", "select", "textarea", "option"}


_FURNITURE = re.compile(
    r"(?:^|[\s_-])(?:nav(?:bar|igation)?|side[-_]?(?:nav|bar)|menu|dropdown|modal|cookie|consent|paywall|"
    r"private-content|gated-content|restricted-content|subscriber-only)(?:$|\s|__)",
    re.I,
)
_PANEL_TAGS = {"div", "section", "p", "ul", "ol", "dl"}
_MEDIA = {"img", "picture", "iframe", "canvas", "video", "audio", "input", "select", "form"}


def _chrome(node: Node) -> bool:
    return (
        node.tag in _CHROME
        or node.attrs.get("role") in _ROLES
        or node.attrs.get("aria-modal") == "true"
        or "popover" in node.attrs
        or bool(_FURNITURE.search(node.attrs.get("class", "")))
    )


# Navigation boxes are tables with a "show" control and links: not the page's reading material.
_NAVBOX = re.compile(r"(?:^|[\s_-])(?:navbox|sidebar)(?:$|[\s_-])", re.I)


def is_furniture(node: Node) -> bool:
    """Navigation, menus, dialogs, consent panels and navigation boxes."""
    return _chrome(node) or bool(_NAVBOX.search(node.attrs.get("class", "")))


def _said(node: Node) -> tuple[Node, ...]:
    return tuple(
        c for c in node.children if c.tag != "#comment" and (c.tag != "#text" or c.text.strip())
    )


def _clean(  # noqa: PLR0913 - what one node hands down to its children
    node: Node,
    *,
    root: bool = False,
    heading: Node | None = None,
    existing: bool = False,
    caption: str = "",
    include_images: bool = False,
    wrapper: bool = False,
    veiled: bool = False,
) -> Node | None:
    # A closed panel hides itself or an only wrapper in it, and every node inside inherits
    # its "visibility: hidden".
    panel = root or wrapper
    veiled = veiled or (panel and node.styles.get("visibility") == "hidden")
    # Previously readable widgets retain their own form/checkbox behaviour. New material
    # never imports a form just because it shares a collapsed container with the answer.
    keep_control = existing and node.tag in {"form", "input"}
    if not keep_control and (_chrome(node) or node.tag in _SKIPPED):
        return None
    if (
        not root
        and node is not heading
        and (
            "hidden" in node.attrs
            or "inert" in node.attrs
            or node.attrs.get("aria-hidden") == "true"
            or node.styles.get("display") == "none"
            or (node.styles.get("visibility") == "hidden" and not veiled)
            or (node.styles.get("opacity") == "0" and not panel)
            or HIDDEN_STYLE.search(node.attrs.get("style", ""))
        )
    ):
        return None
    # A bound panel can wrap a radio group one or more levels down. Read those names
    # before dropping its buttons, but only after checking the group's own visibility.
    if options := explicit_option_group(node, caption=caption, include_images=include_images):
        return options
    alone = panel and len(_said(node)) == 1
    children = [
        c
        for child in node.children
        if (
            c := _clean(
                child,
                heading=heading,
                existing=existing,
                include_images=include_images,
                wrapper=alone,
                veiled=veiled,
            )
        )
        is not None
    ]
    # Some panels repeat the visible value in a visually hidden span (including table cells).
    for index, child in enumerate(children):
        if _SR_ONLY.intersection(child.attrs.get("class", "").split()):
            label = " ".join(text_content(child).split())
            rest = " ".join(text_content(c) for c in children if c is not child)
            if label and label in " ".join(rest.split()):
                children[index] = Node("span")
    return with_children(node, tuple(children))


def _leading_heading(node: Node) -> Node | None:
    first = next((c for c in node.children if c.tag not in {"#text", "#comment"}), None)
    return first if first and first.tag in _HEADINGS else None


def _missing_names(names: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(name[:80] for name in names if promises_text(name))


@dataclass(frozen=True)
class Panels:
    # A replacement enters the visibility pass at the original node's position.
    bodies: Mapping[int, Node | None]
    missing: tuple[str, ...]
    tab_warnings: tuple[str, ...] = ()

    def warning(self, empty_sections: tuple[str, ...] = ()) -> str | None:
        empty_sections = _missing_names(empty_sections)
        missing = (*empty_sections, *_missing_names(self.missing))
        if not missing:
            return None
        count = len(missing)
        what = "answer" if all(name.endswith(("?", "\uff1f")) for name in missing) else "section"
        qualifier = "" if empty_sections else " collapsed"
        phrase = (
            f"{count}{qualifier} {what}{'s' if count != 1 else ''} had no text in the captured page"
        )
        unique = list(dict.fromkeys(name for name in missing if name))
        shown = [f"“{name}”" for name in unique[:3]]
        if not shown:
            names = ""
        elif len(shown) == count:
            names = f" ({', '.join(shown)})"
        else:
            names = f" ({', '.join(shown)}, and {count - len(shown)} more)"
        return INCOMPLETE + phrase + names + "."


def _tab_group(
    node: Node, bodies: dict[int, Node | None], missing: dict[int | str, str], scripts: set[str]
) -> None:
    group = [
        (c, _leading_heading(c)) for c in node.children if c.tag in {"div", "section", "article"}
    ]
    if len(group) < 2 or not all(h and _TAB.search(c.attrs.get("class", "")) for c, h in group):
        return
    headings = [" ".join(text_content(h).split()) for _, h in group if h]
    if not all(headings) or len(set(headings)) != len(headings):
        return
    selector = next(
        (
            s
            for s in node.children
            if s.tag in {"ul", "ol"}
            and [" ".join(text_content(li).split()) for li in s.children if li.tag == "li"]
            == headings
        ),
        None,
    )
    # Before initialization some widgets hide the whole labelled group. A matching script
    # and tab class identify that markup even before the selector is built (UK Biobank).
    if selector is None and not scripts.intersection(
        node.attrs.get("class", "").casefold().split()
    ):
        return
    for child, heading in group:
        panel = _clean(child, root=True, heading=heading)
        if panel and heading:
            if not _loaded(panel, heading):
                bodies[id(child)] = None
                missing[id(child)] = _label(heading, limit=None)
            else:
                bodies[id(child)] = panel
    if selector:
        bodies[id(selector)] = None


def _toggle(node: Node, in_heading: bool) -> bool:
    attrs = node.attrs
    if (
        not attrs.get("aria-controls")
        or not visible(node)
        or attrs.get("aria-haspopup", "false") != "false"
    ):
        return False
    if attrs.get("role") == "tab":
        return attrs.get("aria-selected") == "false"
    return (
        attrs.get("aria-expanded") == "false"
        and (node.tag in {"a", "button"} or attrs.get("role") == "button")
        and (
            in_heading
            or any(child.tag in _HEADINGS for child in walk(node))
            or any(attrs.get(key) == "collapse" for key in ("data-toggle", "data-bs-toggle"))
        )
    )


def _names_no_panel(node: Node, heading: Node | None) -> bool:
    attrs = node.attrs
    return (
        not attrs.get("aria-controls")
        and attrs.get("aria-expanded") == "false"
        and attrs.get("aria-haspopup", "false") == "false"
        and (node.tag in {"a", "button"} or attrs.get("role") == "button")
        and visible(node)
        and (heading is not None or any(c.tag in _HEADINGS for c in walk(node)))
    )


def _label(node: Node | None, *, limit: int | None = 80) -> str:
    if node is None:
        return ""
    raw = (
        " ".join(c.text for c in walk(node) if c.tag == "#text").strip()
        or node.attrs.get("aria-label", "").strip()
        or node.attrs.get("title", "").strip()
        or next(
            (
                (c.attrs.get("alt") or c.attrs.get("title", "")).strip()
                for c in walk(node)
                if c.tag == "img" and (c.attrs.get("alt") or c.attrs.get("title"))
            ),
            "",
        )
    )
    return " ".join("".join(ch for ch in raw if ch.isprintable() or ch.isspace()).split())[:limit]


def _loaded(node: Node, caption: Node | None = None) -> bool:
    pending = [node]
    while pending:
        child = pending.pop()
        if child is caption or child.tag in {"#comment", "script", "template", "style", "noscript"}:
            continue
        if (
            child.tag in _MEDIA
            or child.attrs.get("role") == "img"
            or (child.tag == "#text" and child.text.strip())
        ):
            return True
        pending.extend(child.children)
    return False


def _has_caption(panel: Node, label: str) -> bool:
    # The first line may already be the tab name, or a more informative nested heading.
    for child in walk(panel):
        if child.tag == "pre":
            return False  # The first token of a command can also be the tab name.
        if child.tag in _HEADINGS or child.tag == "input":
            return True
        if child.tag == "#text" and child.text.strip():
            return " ".join(child.text.split()).casefold() == label.casefold()
    return False


_FILE = re.compile(r"\.(?:pdf|csv|tsv|xlsx?|docx?|odt|json|zip)(?:[?#]|$)", re.I)


def _link_menu(node: Node) -> bool:
    """Plain destination links are navigation. A resource list or surrounding prose is content."""
    links = 0
    pending = [node]
    while pending:
        child = pending.pop()
        if child.tag == "a" and child.attrs.get("href"):
            if "download" in child.attrs or _FILE.search(child.attrs["href"]):
                return False
            links += 1
        elif child.tag == "#text" and any(c.isalnum() for c in child.text):
            return False
        else:
            pending.extend(child.children)
    return links > 0


@dataclass(frozen=True)
class _Control:
    node: Node
    caption: Node
    order: int

    def missing_name(self) -> str:
        # A count badge can sit beside the button inside the same heading.
        return _label(self.caption, limit=None) or _label(self.node, limit=None)


# A selector for exactly one element: a class selector or a list of selectors is not one panel.
_ONE_ID = re.compile(r"#[^\s#,]+")


def _collapse_target(node: Node, heading: Node | None) -> str:
    """The id of the panel that a disclosure heading without ARIA state opens (Bootstrap 3)."""
    attrs = node.attrs
    if (
        not any(attrs.get(key) == "collapse" for key in ("data-toggle", "data-bs-toggle"))
        or attrs.get("aria-expanded", "false") != "false"
        or attrs.get("aria-haspopup", "false") != "false"
        or not (node.tag in {"a", "button"} or attrs.get("role") == "button")
        or not visible(node)
        or (heading is None and not any(c.tag in _HEADINGS for c in walk(node)))
    ):
        return ""
    named = attrs.get("data-bs-target") or attrs.get("data-target") or attrs.get("href", "")
    return named[1:] if _ONE_ID.fullmatch(named) else ""


def _linked(
    named: Mapping[str, _Control],
    controls: Mapping[str, _Control],
    targets: Mapping[str, tuple[Node, int] | None],
) -> dict[str, _Control]:
    """The named panels that exist once and that no ARIA control has: never a navigation bar."""
    return {
        ident: ctl
        for ident, ctl in named.items()
        if ident not in controls
        and (target := targets.get(ident))
        and "navbar-collapse" not in target[0].attrs.get("class", "").split()
    }


def _gallery_tab(tab: Node, target: Node) -> bool:
    # An illustration or video already occupies the panel. The tab can be a slide
    # number with only an accessible name, with no textual caption to move.
    return (
        tab.attrs.get("role") == "tab"
        and not any(n.tag == "#text" and n.rect and n.text.strip() for n in walk(tab))
        and any(
            n.tag in {"img", "video", "picture"} or n.attrs.get("role") == "img"
            for n in walk(target)
        )
    )


def _closed(panel: Node) -> bool:
    """A panel without a box, or one folded to no height whose text is hidden or faded out."""
    if panel.rect is None:
        return True
    if panel.rect.height >= 1 or not panel.rect.width:
        return False
    while panel.styles.get("opacity") != "0" and panel.styles.get("visibility") != "hidden":
        inside = _said(panel)
        if len(inside) != 1:
            return False
        panel = inside[0]
    return not panel.was_visible  # text seen while the page was read is shown already


def _panel_after(control: _Control, parents: Mapping[int, Node]) -> Node | None:
    """The closed panel right after a control that names none (cloud.google.com's price FAQ)."""
    start = control.caption
    while (parent := parents.get(id(start))) is not None and not _chrome(parent):
        said = _said(parent)
        after = next(i for i, c in enumerate(said) if c is start) + 1
        if after < len(said):
            panel = said[after]
            closed = panel.tag in _PANEL_TAGS and not _chrome(panel) and _closed(panel)
            return panel if closed else None
        if len(said) != 1:
            return None
        start = parent
    return None


def _body(
    target: Node,
    control: _Control,
    adjacent: bool,
    bodies: dict[int, Node | None],
    missing: dict[int | str, str],
    empty: list[_Control],
    *,
    include_images: bool,
) -> None:
    label = _label(control.node) or _label(control.caption)
    existing = (
        target.attrs.get("role") == "tabpanel"
        or "accordion" in target.attrs.get("class", "").lower()
    )
    if existing and _gallery_tab(control.node, target):
        return
    panel = _clean(
        target, root=True, existing=existing, caption=label, include_images=include_images
    )
    if panel is None:
        return
    if not _loaded(panel, _leading_heading(panel)):
        bodies[id(target)] = None
        empty.append(control)
        missing[id(target)] = control.missing_name()
        return
    if not existing and _link_menu(panel):
        return
    detached = not adjacent or control.node.attrs.get("role") == "tab"
    bare_button = (
        control.caption is control.node
        and control.node.tag == "button"
        and not any(n.tag in _HEADINGS or n.tag == "a" for n in walk(control.node))
    )
    if (detached or bare_button) and label and not _has_caption(panel, label):
        tag = control.caption.tag if control.caption.tag in _HEADINGS else "h3"
        heading = Node(tag, children=(Node("#text", text=label),))
        panel = replace(panel, children=(heading, *panel.children))
    if detached and control.node.attrs.get("role") != "tab" and _label(control.caption) == label:
        bodies[id(control.caption)] = None
    if not existing or panel is not target:
        bodies[id(target)] = panel


def _empty_disclosure(
    node: Node, bodies: dict[int, Node | None], missing: dict[int | str, str]
) -> None:
    if node.tag == "details" and "open" not in node.attrs and node.rect:
        caption = next((c for c in node.children if c.tag == "summary"), None)
        if caption and not _loaded(node, caption):
            missing[id(node)] = _label(caption, limit=None)
            bodies[id(node)] = None
    if node.attrs.get("role") == "tabpanel" and not node.rect:
        caption = _leading_heading(node)
        name = node.attrs.get("aria-label") or _label(caption, limit=None)
        if name and not _loaded(node, caption):
            missing[id(node)] = " ".join(name.split())
            bodies[id(node)] = None


def _caption_heading(ctl: _Control) -> Node | None:
    if ctl.caption.tag in _HEADINGS:
        return ctl.caption
    return next((c for c in walk(ctl.node) if c.tag in _HEADINGS), None)


def has_following_body(
    start: Node,
    heading: Node | None,
    parents: Mapping[int, Node],
    bodies: Mapping[int, Node | None],
) -> bool:
    """Look through sibling wrappers. A lower-level heading is section content in its own right."""
    pending: list[Node] = []
    while (parent := parents.get(id(start))) is not None:
        if _chrome(parent):
            break
        i = next(i for i, c in enumerate(parent.children) if c is start)
        pending[0:0] = reversed(parent.children[i + 1 :])
        start = parent
    while pending:
        original = pending.pop()
        node = bodies.get(id(original), original)
        if node is None or _chrome(node):
            continue
        if node.tag in _HEADINGS:
            if _label(node):
                return bool(heading and node.tag > heading.tag)
            continue
        if node.tag in _MEDIA or (node.tag == "#text" and node.text.strip()):
            return True
        pending.extend(reversed(node.children))
    return False


def _unlinked_bodies(
    controls: list[_Control],
    parents: Mapping[int, Node],
    bodies: dict[int, Node | None],
    missing: dict[int | str, str],
    empty: list[_Control],
    *,
    include_images: bool,
) -> None:
    for ctl in controls:
        after = _panel_after(ctl, parents)
        if after is not None:
            _body(after, ctl, True, bodies, missing, empty, include_images=include_images)
        named = ctl.caption is not ctl.node or any(c.tag in _HEADINGS for c in ctl.node.children)
        if named and (after is None or id(after) not in bodies):
            empty.append(ctl)


def _drop_empty_controls(
    controls: list[_Control],
    parents: dict[int, Node],
    bodies: dict[int, Node | None],
    missing: dict[int | str, str],
) -> None:
    # Make all decisions against the original sequence. Removing a later empty header
    # first would make its following paragraph appear to belong to an earlier header.
    remove: set[int] = set()
    for ctl in controls:
        name = _label(ctl.node) or _label(ctl.caption)
        if _label(ctl.caption) != name or has_following_body(
            ctl.caption, _caption_heading(ctl), parents, bodies
        ):
            continue
        if not ctl.node.attrs.get("aria-controls"):
            missing[id(ctl.node)] = ctl.missing_name()
        remove.add(id(ctl.caption))
    bodies.update(dict.fromkeys(remove))


def _caption_selected(
    selected_tabs: list[Node],
    targets: Mapping[str, tuple[Node, int] | None],
    bodies: dict[int, Node | None],
) -> None:
    for tab in selected_tabs:
        if target := targets.get(tab.attrs.get("aria-controls", "")):
            panel = target[0]
            label = _label(tab)
            if (
                panel.rect
                and panel.attrs.get("role") == "tabpanel"
                and label
                and id(panel) not in bodies
                and not _has_caption(panel, label)
                and any(n.tag == "#text" and n.rect and n.text.strip() for n in walk(panel))
            ):
                heading = Node("h3", children=(Node("#text", text=label),))
                bodies[id(panel)] = replace(panel, children=(heading, *panel.children))


def _bound_bodies(
    controls: Mapping[str, _Control],
    targets: Mapping[str, tuple[Node, int] | None],
    bodies: dict[int, Node | None],
    missing: dict[int | str, str],
    empty: list[_Control],
    *,
    include_images: bool,
) -> None:
    pairs = [(ctl, match) for ident, ctl in controls.items() if (match := targets.get(ident))]
    events = sorted({pos for ctl, (_, pos) in pairs} | {ctl.order for ctl in controls.values()})
    for ctl, (target, pos) in pairs:
        if _closed(target):
            adjacent = bisect_left(events, pos) == bisect_left(events, ctl.order) + 1
            _body(target, ctl, adjacent, bodies, missing, empty, include_images=include_images)


def _reported_missing(
    missing: Mapping[int | str, str],
    recovered: Mapping[int, Node],
    controls: Mapping[str, _Control],
    targets: Mapping[str, tuple[Node, int] | None],
) -> dict[int | str, str]:
    # Empty target IDs also drive served-panel recovery. Suppress only the final notice.
    remaining = {key: name for key, name in missing.items() if key not in recovered}
    if remaining:
        for ident, control in controls.items():
            target = targets.get(ident)
            key = id(target[0]) if target else ident
            if (
                key in remaining
                and control.node.attrs.get("role") == "tab"
                and (
                    control.node.attrs.get("aria-disabled") == "true"
                    or not tab_promises_text(control.node, remaining[key])
                )
            ):
                del remaining[key]
    return remaining


def reading_panels(  # noqa: PLR0912, PLR0915 - one walk gathers every list
    root: Node,
    *,
    base: str = "",
    page: str = "",
    include_images: bool = False,
    product: bool = False,
) -> Panels:
    bodies: dict[int, Node | None] = {}
    controls: dict[str, _Control] = {}
    named: dict[str, _Control] = {}
    empty: list[_Control] = []
    parents: dict[int, Node] = {}
    targets: dict[str, tuple[Node, int] | None] = {}
    missing: dict[int | str, str] = {}
    tablists: list[Node] = []
    selected_tabs: list[Node] = []
    unlinked: list[_Control] = []
    tab_groups: list[Node] = []
    scripts: set[str] = set()
    pending: list[tuple[Node, Node | None, bool]] = [(root, None, False)]
    order = 0
    while pending:
        node, heading, parent_shown = pending.pop()
        order += 1
        if bare_text(node):  # no control, panel or target; it still takes its place in order
            continue
        if _chrome(node) or node.frame_url:
            if node.tag == "head":
                scripts.update(
                    n.attrs.get("src", "")
                    .partition("?")[0]
                    .rsplit("/", 1)[-1]
                    .lower()
                    .removesuffix(".js")
                    for n in node.children
                    if n.tag == "script" and n.attrs.get("src")
                )
            continue
        if node.attrs.get("role") == "tablist" and visible(node):
            tablists.append(node)
        if ident := node.attrs.get("id"):
            targets[ident] = None if ident in targets else (node, order)
        if (
            node.attrs.get("role") == "tab"
            and node.attrs.get("aria-selected") == "true"
            and visible(node)
        ):
            selected_tabs.append(node)
        if _toggle(node, heading is not None):
            for target_id in node.attrs["aria-controls"].split():
                controls[target_id] = _Control(node, heading or node, order)
        else:
            if ident := _collapse_target(node, heading):
                named[ident] = _Control(node, heading or node, order)
            if _names_no_panel(node, heading):
                unlinked.append(_Control(node, heading or node, order))
        if product and (pair := collapsed_product_table(node)):
            slot, table = pair
            bodies[id(slot)] = table
        _empty_disclosure(node, bodies, missing)
        if (
            node.tag in {"div", "section"}
            and (node.rect or parent_shown)
            and _TAB.search(node.attrs.get("class", ""))
        ):
            tab_groups.append(node)
        if node.children:
            parents.update((id(c), node) for c in node.children)
            context = node if node.tag in _HEADINGS else heading
            pending.extend((c, context, node.rect is not None) for c in reversed(node.children))
    for group in tab_groups:
        _tab_group(group, bodies, missing, scripts)
    _missing_targets(root, controls, targets, parents, missing, empty, product)
    linked = _linked(named, controls, targets)
    controls = {**linked, **controls}
    bound = {id(ctl.node) for ctl in linked.values()}
    unlinked = [ctl for ctl in unlinked if id(ctl.node) not in bound]
    _bound_bodies(controls, targets, bodies, missing, empty, include_images=include_images)
    _unlinked_bodies(unlinked, parents, bodies, missing, empty, include_images=include_images)
    recovered = served_tabs(root, parents, {k for k in missing if isinstance(k, int)})
    bodies.update(recovered)
    _caption_selected(selected_tabs, targets, bodies)
    _drop_empty_controls(empty, parents, bodies, missing)
    for key in bound:  # an empty named panel is already listed under the panel itself
        missing.pop(key, None)
    remaining = _reported_missing(missing, recovered, controls, targets)
    names, warnings = tab_warnings(tablists, parents, targets, remaining, base, page)
    return Panels(bodies, names, warnings)


def _missing_targets(
    root: Node,
    controls: dict[str, _Control],
    targets: dict[str, tuple[Node, int] | None],
    parents: dict[int, Node],
    missing: dict[int | str, str],
    empty: list[_Control],
    product: bool,
) -> None:
    # Controls can point into a menu or dialog. Count an absent ID only after checking
    # the whole document, including the excluded furniture.
    absent = controls.keys() - targets.keys()
    if absent:
        absent -= {n.attrs.get("id", "") for n in walk(root)}
        for ident in sorted(absent):
            ctl = controls[ident]
            if product and visible_tab_section(ctl.node, ident, parents):
                continue
            missing[ident] = ctl.missing_name()
            empty.append(ctl)
