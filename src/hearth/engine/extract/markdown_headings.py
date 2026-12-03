"""Remove publishing controls while their block position and link destination are still known."""

import re
from collections.abc import Iterator
from dataclasses import replace
from urllib.parse import parse_qsl, unquote, urlsplit

from hearth.engine.content import ContentNode, Inline, plain
from hearth.engine.extract.inline_text import BLOCK_TAGS
from hearth.engine.urls import clean_url

_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_MARKS = frozenset({"¶", "#", "§", "🔗", "🔗︎", "🔗️"})
_PROSE_BLOCKS = {"p", "li", "td", "th", "dt", "dd"}
_INLINE_WRAPPERS = {
    "abbr",
    "b",
    "bdi",
    "bdo",
    "del",
    "em",
    "font",
    "i",
    "ins",
    "mark",
    "s",
    "small",
    "span",
    "strong",
    "u",
}
_PERMALINK_CLASSES = {"headerlink", "hash-link", "permalink"}
_NOTE_ROLES = {"doc-noteref", "doc-backlink", "doc-biblioref"}
# An unlinked suffix can be a decoration too. Keep the hash in C# and the sign in § 7.
_SUFFIX = re.compile(r"(?:[¶🔗][\ufe0e\ufe0f]?|(?<=\s)[#§])$")


def _page_address(url: str) -> str:
    parts = urlsplit(url)
    port = ":443" if parts.scheme == "https" else ":80"
    return parts._replace(netloc=parts.netloc.removesuffix(port), path=parts.path or "/").geturl()


def document_page(url: str) -> str:
    """Compare with the document or frame URL, even when a base element redirects links."""
    clean = clean_url(url)
    return _page_address(clean.partition("#")[0]) if clean else url.partition("#")[0]


def _is_title(node: ContentNode) -> bool:
    # Sphinx definition signatures become Markdown headings alongside the HTML headings.
    return node.tag in _HEADINGS or (
        node.tag == "dt" and "sig" in node.attrs.get("class", "").split()
    )


def _target(node: ContentNode, base: str, page: str) -> tuple[str | None, bool]:
    """The fragment on this page (empty for the page itself), and MediaWiki's edit action."""
    raw = node.attrs.get("href")
    # An explicit empty href resolves to the base URL; a named anchor has no href at all.
    href = clean_url(raw.strip() or base, base) if raw is not None else None
    if not href or node.attrs.get("role") in _NOTE_ROLES:
        return None, False
    path, _, fragment = href.partition("#")
    edit = False
    if "?" in path:
        path = _page_address(path)
        target = urlsplit(path)
        fields = dict(parse_qsl(target.query))
        # MediaWiki can use its script, the article URL itself, or a section edit route.
        edit = (
            fields.get("action") == "edit"
            and target.netloc == urlsplit(page).netloc
            and (
                target.path.endswith("/index.php")
                or path.partition("?")[0] == page.partition("?")[0]
                or "section" in fields
            )
        )
    same = path == page or _page_address(path) == page
    return unquote(fragment) if same else None, edit


def _anchors(node: ContentNode) -> Iterator[str]:
    for key in ("id", "name"):
        if anchor := node.attrs.get(key):
            yield anchor
    for child in node.children:
        yield from _anchors(child)


def _mark_text(node: ContentNode) -> str:
    if node.tag == "#text":
        return node.text
    if node.tag in {"br", "wbr"}:
        return " "
    if node.tag in _INLINE_WRAPPERS or node.tag in {"code", "kbd", "samp"}:
        return "".join(_mark_text(c) for c in node.children)
    # An image, reference or other embedded item gives the link more than a text mark.
    return "\ufffc"


def _trim_block_edge(node: ContentNode, base: str, page: str, step: int) -> ContentNode | None:
    """None for whitespace only, otherwise the block with a single edge permalink removed."""
    for i in range(len(node.children))[::step]:
        child = node.children[i]
        if child.tag in {"br", "wbr"} or (child.tag == "#text" and not child.text.strip()):
            continue
        if child.tag in _INLINE_WRAPPERS or (child.tag == "a" and "href" not in child.attrs):
            trimmed = _trim_block_edge(child, base, page, step)
            if trimmed is None:
                continue
            if trimmed is child:
                return node
            return replace(node, children=(*node.children[:i], trimmed, *node.children[i + 1 :]))
        if child.tag == "a":
            label = "".join(_mark_text(c) for c in child.children).replace("\u200b", "").strip()
            if (
                label in _MARKS
                and "#" in child.attrs.get("href", "")
                and _target(child, base, page)[0] is not None
            ):
                return replace(node, children=(*node.children[:i], *node.children[i + 1 :]))
        return node
    return None


def _title_inline(
    node: ContentNode, ids: set[str], base: str, page: str, title: str
) -> ContentNode:
    if node.tag == "a":
        fragment, edit = _target(node, base, page)
        label = plain(node).replace("\u200b", "").strip()
        if edit or (fragment is not None and label in _MARKS):
            return Inline("#text")
        if fragment is not None and (not fragment or fragment in ids):
            # Linked titles and RFC section numbers keep their inline markup and spaces.
            if not label or (
                label != title
                and label != title.strip(" ¶#§🔗\ufe0e\ufe0f")
                and not _PERMALINK_CLASSES.isdisjoint(node.attrs.get("class", "").split())
            ):
                return Inline("#text")
            return replace(node, tag="span")
    if not node.children or node.tag in {"sup", "sub", "code", "pre"}:
        return node
    children = tuple(_title_inline(c, ids, base, page, title) for c in node.children)
    return replace(node, children=children)


def _trim_suffix(node: ContentNode) -> ContentNode:
    if node.tag == "#text":
        if node.text.strip() in _MARKS:
            return Inline("#text")
        if match := _SUFFIX.search(node.text.rstrip()):
            return replace(node, text=node.text[: match.start()].rstrip())
        return node
    if node.tag not in _HEADINGS | {"dt", "span", "b", "strong", "i", "em"}:
        return node
    for i in reversed(range(len(node.children))):
        child = node.children[i]
        if child.tag == "#text" and not child.text.strip():
            continue
        trimmed = _trim_suffix(child)
        if trimmed is not child:
            return replace(node, children=(*node.children[:i], trimmed, *node.children[i + 1 :]))
        break
    return node


def _control(node: ContentNode, ids: set[str], base: str, page: str) -> bool:
    paragraph = node.tag == "p"
    while node.tag in {"span", "p"}:
        parts = [c for c in node.children if c.tag != "#text" or c.text.strip()]
        if len(parts) != 1:
            return False
        node = parts[0]
    if node.tag != "a":
        return False
    fragment, edit = _target(node, base, page)
    return edit or (
        not paragraph
        and fragment is not None
        and (not fragment or fragment in ids or plain(node).strip() in _MARKS)
    )


def _adjacent(
    children: list[ContentNode], i: int, step: int, ids: set[str], base: str, page: str
) -> list[int]:
    """Standalone controls beside a heading. A link starting a sentence is body content."""
    found: list[int] = []
    j = i + step
    while 0 <= j < len(children):
        node = children[j]
        if _control(node, ids, base, page):
            found.append(j)
            if node.tag == "p":
                break
        elif node.tag in BLOCK_TAGS:
            break
        elif node.tag != "#text" or node.text.strip():
            return []
        j += step
    return found


def clean_block_controls(node: ContentNode, base: str, page: str) -> ContentNode:
    """Clean prose edges and direct headings before the emitter can flatten their links."""
    if not node.children:
        return node
    if node.tag in _PROSE_BLOCKS:
        for step in (1, -1):
            node = _trim_block_edge(node, base, page, step) or node
    elif node.tag == "div" and (anchor := node.attrs.get("id")):
        # RFC listings put the permalink beside the pre, pointing to their shared wrapper.
        parts = [c for c in node.children if c.tag != "#text" or c.text.strip()]
        if (
            len(parts) == 2
            and parts[0].tag == "pre"
            and parts[1].tag == "a"
            and _target(parts[1], base, page)[0] == anchor
        ):
            return _trim_block_edge(node, base, page, -1) or node
    children = [
        c for c in node.children if "mw-editsection" not in c.attrs.get("class", "").split()
    ]
    changed = len(children) != len(node.children)
    dropped: set[int] = set()
    section = node.attrs.get("id") if node.tag in {"section", "div", "article", "header"} else None
    for i, child in enumerate(children):
        if not _is_title(child):
            continue
        ids = set(_anchors(child))
        if section:
            # Only the first heading labels its enclosing section (Sphinx and RFC).
            ids.add(section)
            section = None
        for step in (-1, 1):
            dropped.update(_adjacent(children, i, step, ids, base, page))
        title = _title_inline(child, ids, base, page, plain(child).strip())
        # Check the joined title first: C<span>#</span> also spells C#.
        label = plain(title).strip()
        children[i] = (
            _trim_suffix(title) if label not in _MARKS and _SUFFIX.search(label) else title
        )
        changed = True
    if not changed:
        return node
    # A few layouts wrap the title itself in the permalink.
    if node.tag == "a" and any(c.tag in _HEADINGS for c in children):
        fragment, _ = _target(node, base, page)
        if fragment is not None and (not fragment or fragment in _anchors(node)):
            node = replace(node, tag="span")
    return replace(node, children=tuple(c for i, c in enumerate(children) if i not in dropped))


def heading_fragment(node: ContentNode, base: str, page: str) -> ContentNode:
    """Use the same rule on parsed HTML fragments as on nodes from a rendered snapshot."""
    if node.children:
        children = tuple(heading_fragment(c, base, page) for c in node.children)
        if any(c is not old for c, old in zip(children, node.children, strict=True)):
            node = replace(node, children=children)
    return clean_block_controls(node, base, page)
