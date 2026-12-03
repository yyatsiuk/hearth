"""Option-value groups (variant buttons, swatches, radios) emitted as one concise line.

Product pages often render color, capacity or size choices as groups of `<button>`
elements or small swatch `<img>` tiles whose visible or accessible names (`aria-label`,
`title`, `img[alt]`, `img[title]`) carry the option values. Ordinary button pruning and
small-image filtering drop them, leaving headings such as "Color" or "Capacity" empty.
"""

from __future__ import annotations

import re
from dataclasses import replace

from hearth.engine.extract.page_completeness import visible
from hearth.engine.extract.selection.controls import hidden
from hearth.engine.snapshot.page import Node, Rect, walk

_SKIP_CONTAINERS = frozenset(
    {
        "a",
        "aside",
        "button",
        "code",
        "footer",
        "header",
        "nav",
        "pre",
        "select",
        "table",
        "tbody",
        "tfoot",
        "thead",
        "tr",
    }
)
_SKIP_ROLES = frozenset(
    {
        "banner",
        "complementary",
        "contentinfo",
        "menu",
        "menubar",
        "navigation",
        "tablist",
        "toolbar",
    }
)
_OPTION_ROLES = frozenset({"option", "radio"})
_GROUP_ROLES = frozenset({"radiogroup"})
_HEADINGS = frozenset({"h2", "h3", "h4", "h5", "h6"})
_LABEL_TAGS = _HEADINGS | {"div", "label", "legend", "p", "span", "strong", "b", "dt"}
_COMPLEX = frozenset(
    {"table", "pre", "code", "ul", "ol", "dl", "blockquote", "details", "iframe", "form", "h1"}
)
_MAX_OPTION_CHARS = 60
_MAX_OPTION_WORDS = 8
_MAX_LABEL_CHARS = 50
_MAX_LABEL_WORDS = 6
_SWATCH_MAX_PX = 200.0
_ACTION_LABEL = re.compile(
    r"^(?:"
    r"add to (?:cart|bag|list|wish ?list|favorites?)|buy now|shop now|order now|"
    r"submit|send|search|clear(?: all| search.*)?|reset|apply|filter|sort(?: by)?|"
    r"close|cancel|ok|confirm|done|save|edit|delete|remove|print|"
    r"next|prev(?:ious)?|back|forward|more|less|plus|minus|increase|decrease|"
    r"(?:show|view|see|load|read|learn) (?:more|less|all|details?|video|image|photo|full).*|"
    r"(?:open|close|toggle|expand|collapse|hide|zoom|play|pause|mute|unmute)\b.*|"
    r"(?:go to|jump to|skip to)\b.*|"
    r"(?:log ?in|sign ?(?:in|up|out)|register|subscribe|follow|unfollow|like|dislike|"
    r"upvote|downvote|report|reply|helpful|chat|contact|inquire|compare|"
    r"share|copy|bookmark|tweet|email)\b.*|"
    r"(?:slide|image|photo|video|page|tab|item|carousel)\s*\d+$|"
    r"(?:please )?(?:select|choose|pick)(?: an? (?:item|option))?$"
    r")$",
    re.I,
)
_PICK_PREFIX = re.compile(r"^(?:select|choose)\s+", re.I)
_FULLWIDTH_COLON = "\uff1a"


def _visible_text(node: Node) -> str:
    return " ".join(n.text.strip() for n in visible(node) if n.tag == "#text" and n.text.strip())


def _plain_text(node: Node) -> str:
    # Layout-free snapshots (static HTML / tests) have rect=None on every node.
    if node.rect is not None:
        return _visible_text(node)
    parts: list[str] = []
    pending = [node]
    while pending:
        cur = pending.pop()
        if cur.tag in {"script", "style", "template", "noscript", "svg", "#comment"} or hidden(cur):
            continue
        if cur.tag == "#text" and cur.text.strip():
            parts.append(cur.text.strip())
        pending.extend(reversed(cur.children))
    return " ".join(parts)


def _valid_option_name(raw: str) -> str:
    name = " ".join(raw.split()).strip(" \t\r\n·|/")
    if (
        not name
        or len(name) > _MAX_OPTION_CHARS
        or len(name.split()) > _MAX_OPTION_WORDS
        or not any(ch.isalnum() for ch in name)
        or name.endswith((".", "?", "!"))
        or _ACTION_LABEL.fullmatch(name)
    ):
        return ""
    return name


def _image_name(node: Node) -> str:
    imgs = [n for n in visible(node) if n.tag == "img"]
    if len(imgs) != 1:
        return ""
    img = imgs[0]
    if img.rect and (img.rect.width >= _SWATCH_MAX_PX or img.rect.height >= _SWATCH_MAX_PX):
        return ""
    return img.attrs.get("alt", "").strip() or img.attrs.get("title", "").strip()


def _has_link(node: Node) -> bool:
    return any(child.tag == "a" and child.attrs.get("href", "").strip() for child in walk(node))


def _swatch_raw_name(node: Node, *, role: str) -> str:
    # Non-button options that already show visible text (such as `<label><input type="radio">Cash`
    # or `<li role="option">Spring</li>`) stay in the tree so `selected_state.py` can scope them.
    # Only textless swatches (small `<img>` with alt/title, or `title`/`aria-label` tiles) need
    # promotion because ordinary rendering drops them completely.
    if node.tag == "img":
        return _image_name(node)
    swatch_tags = {"div", "li", "span", "a", "label"}
    if node.tag not in swatch_tags and role not in _OPTION_ROLES | {"button"}:
        return ""
    if _has_link(node) or _plain_text(node):
        return ""
    if any(
        c is not node
        and (c.tag in {"button", "input"} or c.attrs.get("role") in _OPTION_ROLES | {"button"})
        for c in walk(node)
    ):
        return ""
    attrs = node.attrs
    return (
        _PICK_PREFIX.sub("", attrs.get("aria-label", "").strip())
        or attrs.get("title", "").strip()
        or _image_name(node)
    )


def _option_name(node: Node, *, allow_swatch: bool) -> tuple[str, bool] | None:
    """Return the option name and whether a button or selection attribute identifies a choice."""
    attrs = node.attrs
    if (
        node.tag == "#text"
        or hidden(node)
        or any(c.tag in _COMPLEX for c in walk(node))
        or attrs.get("aria-haspopup", "false") != "false"
        or "aria-expanded" in attrs
        or attrs.get("type", "").lower() in {"submit", "reset"}
    ):
        return None
    has_state = any(
        key in attrs for key in ("aria-pressed", "aria-checked", "aria-selected", "aria-current")
    )
    is_button = node.tag == "button" or attrs.get("role") == "button"
    if is_button:
        if _has_link(node):
            return None
        raw = (
            _plain_text(node)
            or _PICK_PREFIX.sub("", attrs.get("aria-label", "").strip())
            or attrs.get("title", "").strip()
            or _image_name(node)
        )
    elif allow_swatch:
        raw = _swatch_raw_name(node, role=attrs.get("role", ""))
    else:
        return None
    name = _valid_option_name(raw)
    return (name, is_button or has_state) if name else None


def _group_values(node: Node, *, allow_swatch: bool) -> tuple[tuple[str, ...], bool] | None:
    """If `node` holds only option controls/swatches (no unrelated prose), return their names."""
    if hidden(node) or (node.tag == "#text" and not node.text.strip()):
        return (), False
    if node.tag == "#text" or node.attrs.get("role") in _SKIP_ROLES:
        return None
    direct = _option_name(node, allow_swatch=allow_swatch)
    if direct is not None:
        return (direct[0],), direct[1]
    if node.tag in _SKIP_CONTAINERS | _COMPLEX | {"img", "input", "textarea", "select"}:
        return None
    values: list[str] = []
    has_control = False
    for child in node.children:
        if child.tag == "#comment" or (child.tag == "#text" and not child.text.strip()):
            continue
        if child.tag == "svg" and (
            not child.rect
            or child.rect.width < _SWATCH_MAX_PX
            or child.rect.height < _SWATCH_MAX_PX
        ):
            continue
        sub = _group_values(child, allow_swatch=allow_swatch)
        if sub is None:
            return None
        values.extend(sub[0])
        has_control = has_control or sub[1]
    return (tuple(values), has_control) if values else None


def _label_text(node: Node) -> str:
    if node.tag not in _LABEL_TAGS or hidden(node):
        return ""
    if any(c.tag in _COMPLEX | {"a", "button", "input"} for c in walk(node)):
        return ""
    text = _plain_text(node)
    if (
        not text
        or len(text) > _MAX_LABEL_CHARS
        or len(text.split()) > _MAX_LABEL_WORDS
        or text.endswith((".", "?", "!"))
        or not any(ch.isalpha() for ch in text)
    ):
        return ""
    return text


def _merged_options(label: str, values: tuple[str, ...]) -> tuple[str, list[str]]:
    seen: list[str] = []
    folded: set[str] = set()
    head = label.strip()
    if ":" in head or _FULLWIDTH_COLON in head:
        sep = ":" if ":" in head else _FULLWIDTH_COLON
        key, _, selected = head.partition(sep)
        head = key.strip()
        if selected.strip():
            # Preserve the page's currently selected value if it is not repeated in the options.
            sel = selected.strip()
            if not any(v.casefold() == sel.casefold() for v in values):
                seen.append(sel)
                folded.add(sel.casefold())
    for val in values:
        key_fold = val.casefold()
        if key_fold not in folded:
            folded.add(key_fold)
            seen.append(val)
    return head, seen


def _format_options(label: str, values: tuple[str, ...]) -> str:
    head, seen = _merged_options(label, values)
    shown = ", ".join(seen)
    return f"{head}: {shown}" if head else shown


def _option_paragraph(
    text: str, rect: Rect | None, options: tuple[Node, ...], *, include_images: bool
) -> Node:
    paragraph = Node("p", rect=rect, children=(Node("#text", text=text, rect=rect),))
    if not include_images:
        return paragraph
    images = tuple(n for option in options for n in visible(option) if n.tag == "img")
    return Node("div", rect=rect, children=(paragraph, *images)) if images else paragraph


def explicit_option_group(
    node: Node, *, caption: str = "", include_images: bool = False
) -> Node | None:
    """A labelled `role="radiogroup"` / `<fieldset>` holding only options."""
    if not (node.tag == "fieldset" or node.attrs.get("role") in _GROUP_ROLES):
        return None
    if node.attrs.get("aria-multiselectable") == "true":
        return None
    legend = next((c for c in node.children if c.tag == "legend"), None)
    label = _label_text(legend) if legend else node.attrs.get("aria-label", "").strip()
    label = label or caption
    if not label:
        return None
    rest = tuple(c for c in node.children if c is not legend)
    values: list[str] = []
    for child in rest:
        if child.tag == "#comment" or (child.tag == "#text" and not child.text.strip()):
            continue
        sub = _group_values(child, allow_swatch=True)
        if sub is None:
            return None
        values.extend(sub[0])
    _, seen = _merged_options(label, tuple(values))
    if not seen:
        return None
    return _option_paragraph(
        _format_options(label, tuple(values)), node.rect, rest, include_images=include_images
    )


def _match_options(
    significant: list[tuple[int, Node]], idx: int
) -> tuple[tuple[str, ...], bool, int] | None:
    """Match a direct run of options or a single option-group container starting at `idx`."""
    next_child = significant[idx][1]
    if _option_name(next_child, allow_swatch=True) is not None:
        run_end = idx
        vals: list[str] = []
        has_control = False
        while run_end < len(significant):
            opt = _option_name(significant[run_end][1], allow_swatch=True)
            if opt is None:
                break
            vals.append(opt[0])
            has_control = has_control or opt[1]
            run_end += 1
        return tuple(vals), has_control, run_end
    grouped = _group_values(next_child, allow_swatch=True)
    return (grouped[0], grouped[1], idx + 1) if grouped is not None else None


def _heading_has_body_after(significant: list[tuple[int, Node]], after: int) -> bool:
    """True when a heading + filter-pills bar is followed by section body (e.g. a card list)."""
    if after >= len(significant):
        return False
    nxt = significant[after][1]
    if nxt.tag in _HEADINGS or _label_text(nxt):
        return False
    return bool(_plain_text(nxt)) or nxt.tag in {"ul", "ol", "table"}


_IGNORED_SIBLINGS = frozenset(
    {"#comment", "script", "style", "template", "noscript", "link", "meta"}
)


def _labeled_children(
    children: tuple[Node, ...], *, include_images: bool
) -> tuple[Node, ...] | None:
    """Replace `label + option-controls` sibling patterns inside one container."""
    significant = [
        (i, c)
        for i, c in enumerate(children)
        if c.tag not in _IGNORED_SIBLINGS and (c.tag != "#text" or c.text.strip())
    ]
    if len(significant) < 2:
        return None
    replaced: dict[int, Node | None] = {}
    idx = 0
    while idx < len(significant):
        pos, child = significant[idx]
        label = _label_text(child)
        matched = (
            _match_options(significant, idx + 1) if label and idx + 1 < len(significant) else None
        )
        if matched is not None:
            vals, has_control, run_end = matched
            _, seen = _merged_options(label, vals)
            is_heading = child.tag in _HEADINGS or any(c.tag in _HEADINGS for c in walk(child))
            bare_colon = label.endswith((":", _FULLWIDTH_COLON)) or is_heading
            # A single explicitly selected value is also a choice beside a plain caption.
            selected = len(seen) == 1 and any(
                n.attrs.get("aria-pressed") in {"true", "false"}
                for _, group in significant[idx + 1 : run_end]
                for n in walk(group)
            )
            enough = len(seen) >= 2 or (len(seen) == 1 and has_control and (bare_colon or selected))
            if enough and not (is_heading and _heading_has_body_after(significant, run_end)):
                text = _format_options(label, vals)
                options = tuple(c for _, c in significant[idx + 1 : run_end])
                replaced[pos] = _option_paragraph(
                    text, child.rect or options[0].rect, options, include_images=include_images
                )
                for k in range(idx + 1, run_end):
                    replaced[significant[k][0]] = None
                idx = run_end
                continue
        idx += 1
    if not replaced:
        return None
    return tuple(new for i, c in enumerate(children) if (new := replaced.get(i, c)) is not None)


def with_option_groups(node: Node, *, include_images: bool) -> Node:
    """Materialize labelled option-button / swatch-image groups inside `node`'s direct children."""
    if node.tag in _SKIP_CONTAINERS or node.attrs.get("role") in _SKIP_ROLES:
        return node
    # Skip review/feedback forms with free-text boxes so star ratings do not turn into options.
    if node.tag == "form" and any(c.tag == "textarea" for c in walk(node)):
        return node
    updated = _labeled_children(node.children, include_images=include_images)
    return replace(node, children=updated) if updated is not None else node
