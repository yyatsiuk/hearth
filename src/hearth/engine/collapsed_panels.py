"""Find reading material that a visible disclosure or a group of headed tabs identifies."""

import re
from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass, replace

from hearth.engine.page_completeness import INCOMPLETE
from hearth.engine.selection_controls import visible
from hearth.engine.snapshot import Node, _with_children, text_content, walk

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
_MEDIA = {"img", "picture", "iframe", "canvas", "video", "audio", "input", "select", "form"}


def _chrome(node: Node) -> bool:
    return (
        node.tag in _CHROME
        or node.attrs.get("role") in _ROLES
        or node.attrs.get("aria-modal") == "true"
        or "popover" in node.attrs
        or bool(_FURNITURE.search(node.attrs.get("class", "")))
    )


_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*0)\s*(?:!important\s*)?(?:;|$)",
    re.I,
)


def _clean(
    node: Node, *, root: bool = False, heading: Node | None = None, existing: bool = False
) -> Node | None:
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
            or node.styles.get("visibility") == "hidden"
            or node.styles.get("opacity") == "0"
            or _HIDDEN_STYLE.search(node.attrs.get("style", ""))
        )
    ):
        return None
    children = [
        c
        for child in node.children
        if (c := _clean(child, heading=heading, existing=existing)) is not None
    ]
    # Some panels repeat the visible value in a visually hidden span (including table cells).
    for index, child in enumerate(children):
        if _SR_ONLY.intersection(child.attrs.get("class", "").split()):
            label = " ".join(text_content(child).split())
            rest = " ".join(text_content(c) for c in children if c is not child)
            if label and label in " ".join(rest.split()):
                children[index] = Node("span")
    return _with_children(node, tuple(children))


def _leading_heading(node: Node) -> Node | None:
    first = next((c for c in node.children if c.tag not in {"#text", "#comment"}), None)
    return first if first and first.tag in _HEADINGS else None


@dataclass(frozen=True)
class Panels:
    # A replacement enters the visibility pass at the original node's position.
    bodies: Mapping[int, Node | None]
    missing: tuple[str, ...]

    def warning(self) -> str | None:
        if not self.missing:
            return None
        count = len(self.missing)
        what = (
            "answer" if all(name.endswith(("?", "\uff1f")) for name in self.missing) else "section"
        )
        phrase = (
            f"{count} collapsed {what}{'s' if count != 1 else ''} had no text in the captured page"
        )
        unique = list(dict.fromkeys(name for name in self.missing if name))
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
                missing[id(child)] = _label(heading)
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


def _label(node: Node | None) -> str:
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
    return " ".join("".join(ch for ch in raw if ch.isprintable() or ch.isspace()).split())[:80]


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


def _body(
    target: Node,
    control: _Control,
    adjacent: bool,
    bodies: dict[int, Node | None],
    missing: dict[int | str, str],
) -> None:
    label = _label(control.node) or _label(control.caption)
    existing = (
        target.attrs.get("role") == "tabpanel"
        or "accordion" in target.attrs.get("class", "").lower()
    )
    # Image-gallery selectors often have only a slide number as their accessible name.
    # A video or illustration already occupies that panel and has no textual caption to move.
    if (
        existing
        and control.node.attrs.get("role") == "tab"
        and not any(n.tag == "#text" and n.rect and n.text.strip() for n in walk(control.node))
        and any(
            n.tag in {"img", "video", "picture"} or n.attrs.get("role") == "img"
            for n in walk(target)
        )
    ):
        return
    panel = _clean(target, root=True, existing=existing)
    if panel is None:
        return
    if not _loaded(panel, _leading_heading(panel)):
        bodies[id(target)] = None
        if control.caption.tag in _HEADINGS or _label(control.caption) == label:
            bodies[id(control.caption)] = None
        missing[id(target)] = label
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
            missing[id(node)] = _label(caption)
            bodies[id(node)] = None
    if node.attrs.get("role") == "tabpanel" and not node.rect:
        caption = _leading_heading(node)
        name = node.attrs.get("aria-label") or _label(caption)
        if name and not _loaded(node, caption):
            missing[id(node)] = " ".join(name.split())[:80]
            bodies[id(node)] = None


_AccordionSummary = tuple[tuple[Node, ...], tuple[Node, ...], bool, str]


def _accordion_summaries(
    root: Node, bodies: dict[int, Node | None]
) -> tuple[dict[int, Node], dict[int, _AccordionSummary], list[Node]]:
    stack: list[tuple[Node, bool]] = [(root, False)]
    parent_of: dict[int, Node] = {}
    summary: dict[int, _AccordionSummary] = {}
    toggles_found: list[Node] = []
    while stack:
        node, expanded = stack.pop()
        if not expanded:
            if _chrome(node) or node.frame_url or id(node) in bodies:
                summary[id(node)] = ((), (), False, "")
                continue
            stack.append((node, True))
            for child in reversed(node.children):
                parent_of[id(child)] = node
                stack.append((child, False))
            continue
        toggles: list[Node] = []
        headings: list[Node] = []
        has_media = node.tag in _MEDIA or node.attrs.get("role") == "img"
        parts: list[str] = [node.text] if node.tag == "#text" and node.text else []
        if (
            node.attrs.get("aria-expanded") == "false"
            and not node.attrs.get("aria-controls")
            and node.attrs.get("aria-haspopup", "false") == "false"
            and (node.tag in {"a", "button"} or node.attrs.get("role") == "button")
            and visible(node)
        ):
            toggles.append(node)
            toggles_found.append(node)
        if node.tag in _HEADINGS - {"h1"} and visible(node):
            headings.append(node)
        for child in node.children:
            c_toggles, c_headings, c_media, c_text = summary.get(id(child), ((), (), False, ""))
            toggles.extend(c_toggles)
            headings.extend(c_headings)
            has_media = has_media or c_media
            if c_text:
                parts.append(c_text)
        summary[id(node)] = (
            tuple(toggles),
            tuple(headings),
            has_media,
            " ".join(" ".join(parts).split()),
        )
    return parent_of, summary, toggles_found


def _has_sibling_body(
    box: Node, parent_of: dict[int, Node], summary: dict[int, _AccordionSummary]
) -> bool:
    """True if an immediately following sibling holds body content for this header wrapper."""
    cur: Node | None = box
    while cur is not None:
        parent = parent_of.get(id(cur))
        if parent is None:
            return False
        siblings = parent.children
        idx = next((i for i, c in enumerate(siblings) if c is cur), -1)
        for sib in siblings[idx + 1 :]:
            s_toggles, s_headings, s_media, s_text = summary.get(id(sib), ((), (), False, ""))
            if s_text or s_media or s_toggles or s_headings:
                return not (s_toggles or s_headings)
        if parent.tag not in {"section", "div", "article", "li"}:
            return False
        p_toggles, p_headings, _, _ = summary.get(id(parent), ((), (), False, ""))
        if len(p_toggles) != 1 or len(p_headings) != 1:
            return False
        cur = parent
    return False


def _empty_headed_accordions(
    root: Node, bodies: dict[int, Node | None], missing: dict[int | str, str]
) -> None:
    """Headed expand/collapse sections without `aria-controls` whose body is absent from the DOM."""
    parent_of, summary, toggles_found = _accordion_summaries(root, bodies)
    for toggle in toggles_found:
        cur: Node | None = toggle
        box: Node | None = None
        while cur is not None:
            t_list, h_list, _, _ = summary.get(id(cur), ((), (), False, ""))
            if len(t_list) > 1 or len(h_list) > 1:
                break
            if (
                cur.tag in {"section", "div", "article", "li"}
                and len(t_list) == 1
                and len(h_list) == 1
            ):
                box = cur
                break
            cur = parent_of.get(id(cur))
        if box is None or id(box) in bodies:
            continue
        _, h_list, has_media, all_text = summary[id(box)]
        heading = h_list[0]
        heading_text = " ".join(text_content(heading).split())
        if (
            not heading_text
            or has_media
            or all_text != heading_text
            or _has_sibling_body(box, parent_of, summary)
        ):
            continue
        if label := _label(heading) or _label(toggle):
            missing[id(box)] = label
            bodies[id(box)] = None


def reading_panels(root: Node) -> Panels:
    bodies: dict[int, Node | None] = {}
    controls: dict[str, _Control] = {}
    targets: dict[str, tuple[Node, int] | None] = {}
    missing: dict[int | str, str] = {}
    tab_groups: list[Node] = []
    scripts: set[str] = set()
    pending: list[tuple[Node, Node | None, bool]] = [(root, None, False)]
    order = 0
    while pending:
        node, heading, parent_shown = pending.pop()
        order += 1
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
        if ident := node.attrs.get("id"):
            targets[ident] = None if ident in targets else (node, order)
        if _toggle(node, heading is not None):
            for target_id in node.attrs["aria-controls"].split():
                controls[target_id] = _Control(node, heading or node, order)
        _empty_disclosure(node, bodies, missing)
        if (
            node.tag in {"div", "section"}
            and (node.rect or parent_shown)
            and _TAB.search(node.attrs.get("class", ""))
        ):
            tab_groups.append(node)
        if node.children:
            context = node if node.tag in _HEADINGS else heading
            pending.extend((c, context, node.rect is not None) for c in reversed(node.children))
    for group in tab_groups:
        _tab_group(group, bodies, missing, scripts)
    # Controls can point into a menu or dialog. Count an absent ID only after checking
    # the whole document, including the excluded furniture.
    absent = controls.keys() - targets.keys()
    if absent:
        absent -= {n.attrs.get("id", "") for n in walk(root)}
        for ident in sorted(absent):
            ctl = controls[ident]
            name = _label(ctl.node) or _label(ctl.caption)
            missing[ident] = name
            if ctl.caption.tag in _HEADINGS or _label(ctl.caption) == name:
                bodies[id(ctl.caption)] = None
    pairs = [(ctl, match) for ident, ctl in controls.items() if (match := targets.get(ident))]
    events = sorted({pos for ctl, (_, pos) in pairs} | {ctl.order for ctl in controls.values()})
    for ctl, (target, pos) in pairs:
        if not target.rect:
            adjacent = bisect_left(events, pos) == bisect_left(events, ctl.order) + 1
            _body(target, ctl, adjacent, bodies, missing)
    _empty_headed_accordions(root, bodies, missing)
    return Panels(bodies, tuple(missing.values()))
