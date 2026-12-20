"""Plain containers that act as navigation around an independently titled reading."""

import re
from dataclasses import replace
from importlib.resources import files
from urllib.parse import urlsplit

from hearth.engine.extract.widget_chrome import trailing_policy_row
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.text.links import clean_url

_GROUP = {"div", "section", "header", "ul", "ol"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_PHRASES = (
    files("hearth.engine.extract").joinpath("footer_phrases.txt").read_text("utf-8").splitlines()
)


def _phrases(kind: str) -> re.Pattern[str]:
    forms = []
    for line in _PHRASES:
        if line.startswith(kind + "."):
            language, *entries = line.split("|")
            for phrase in entries:
                pattern = re.escape(phrase.casefold())
                # A Japanese or Chinese label can adjoin the next word without a space.
                if language.rsplit(".", 1)[-1] not in {"ja", "zh"}:
                    pattern = rf"(?<!\w){pattern}(?!\w)"
                forms.append(pattern)
    return re.compile("|".join(forms))


_FOOTER = _phrases("footer")
_QUALIFIED_FOOTER = _phrases("qualified")
_SOCIAL = _phrases("social")
_INVITATION = _phrases("prefix")


def _label(node: Node) -> str:
    return " ".join(text_content(node).casefold().replace("\u2019", "'").split())


def _only(node: Node, tags: set[str]) -> bool:
    """All readable text belongs to one of these elements."""
    if node.tag in tags:
        return True
    if node.frame_url or node.tag in {"pre", "table", "figure", "article", "details"}:
        return False
    return not node.text.strip() and all(_only(child, tags) for child in node.children)


def _anchors(node: Node) -> list[Node]:
    return [c for c in walk(node) if c.tag == "a" and c.attrs.get("href")]


def _site_links(node: Node, base: str) -> bool:
    if node.tag not in _GROUP or not _only(node, {"a"}):
        return False
    # A collection of links is not itself a menu. Look for the homepage or a
    # language alternate before the independent title, never in the reading.
    if not (anchors := _anchors(node)):
        return False
    names = re.sub(
        r"([a-z])([A-Z])", r"\1 \2", node.attrs.get("id", "") + " " + node.attrs.get("class", "")
    )
    if len(anchors) >= 2 and re.search(
        r"(?:^|[\W_])(?:menu|nav|navbar|navigation)(?:$|[\W_])", names, re.I
    ):
        return True
    for a in anchors:
        if a.attrs.get("hreflang"):
            return True
        url = clean_url(a.attrs["href"], base)
        if url and urlsplit(url).netloc == urlsplit(base).netloc:
            target = urlsplit(url)
            if target.path in {"", "/"} and not (target.query or target.fragment):
                return True
    return False


def _empty_search(node: Node, snapshot: PageSnapshot) -> bool:
    if node.tag != "form" and node.attrs.get("role") != "search":
        return False
    if not _only(node, _HEADINGS | {"label", "legend", "a"}):
        return False
    # The visible tree has already shed input controls. Inspect the matching
    # original before discarding their labels; ambiguous legacy captures stay.
    forms = [
        c
        for c in walk(snapshot.root)
        if c.tag == node.tag and c.attrs == node.attrs and c.backend_node_id == node.backend_node_id
    ]
    return bool(forms) and all(_unfilled(form) for form in forms)


def _unfilled(node: Node) -> bool:
    raw = list(walk(node))
    if not (
        node.attrs.get("role") == "search"
        or re.search(r"\b(search|filter)\b", node.attrs.get("action", "").lower())
        or any(
            c.attrs.get("type") == "search"
            or (c.tag in _HEADINGS and re.search(r"\b(search|filter)\b", _label(c)))
            for c in raw
        )
    ):
        return False
    fields = [
        c
        for c in raw
        if c.tag == "input"
        and c.attrs.get("type", "text") not in {"hidden", "submit", "reset", "button", "image"}
    ]
    if any(c.tag == "textarea" and (c.input_value or _label(c)) for c in raw):
        return False
    for field in fields:
        if field.attrs.get("type") in {"checkbox", "radio"}:
            if "checked" in field.attrs:
                return False
        elif field.input_value or (field.input_value is None and field.attrs.get("value")):
            # A live reading, even an empty one, outranks the value the markup started with.
            return False
    for select in (c for c in raw if c.tag == "select"):
        options = [c for c in walk(select) if c.tag == "option"]
        for index, option in enumerate(options):
            if "selected" not in option.attrs:
                continue
            # A broad first choice is a prompt; a specific first choice still filters.
            if index or (
                option.attrs.get("value", _label(option))
                and not re.match(r"^(?:all|any|select|choose)\b", _label(option))
            ):
                return False
    return any(c.tag in {"label", "input", "select"} for c in raw)


def _social_link(node: Node) -> bool:
    return bool(
        _SOCIAL.search(_label(node))
        or "me" in node.attrs.get("rel", "").split()
        or node.attrs.get("type") in {"application/rss+xml", "application/atom+xml"}
    )


def _footer(node: Node, *, after_article: bool) -> bool:
    if node.tag not in _GROUP:
        return False
    first = next((n for n in walk(node) if n.tag in _HEADINGS or n.text.strip()), None)
    heading = _label(first) if first and first.tag in _HEADINGS else ""
    # A named footer outside the article may contain ordinary publisher text.
    # Protect a wrapper that also contains another reading or its data.
    announced = bool(_FOOTER.fullmatch(heading) or _QUALIFIED_FOOTER.match(heading))
    if (
        announced
        and after_article
        and not any(
            n.frame_url or n.tag in {"article", "table", "pre", "details", "form"}
            for n in walk(node)
        )
    ):
        return True
    if not _only(node, _HEADINGS | {"a"}):
        return False
    links = _anchors(node)
    if announced or (links and _INVITATION.match(heading)):
        return True
    return (
        (after_article or bool(_SOCIAL.fullmatch(heading)))
        and len(links) >= 2
        and all(_social_link(a) for a in links)
    )


def _trailing_footers(node: Node, trailing: set[int], outside_article: set[int]) -> set[int]:
    """Peel a consecutive suffix; a real paragraph after a list makes it in-flow."""
    removed: set[int] = set()

    def peel(n: Node) -> bool:
        if id(n) in trailing and _footer(n, after_article=id(n) in outside_article):
            removed.add(id(n))
            return True
        if n.frame_url or n.tag in {"form", "pre", "table", "figure", "details", "a", "img"}:
            return False
        return not n.text.strip() and all(peel(c) for c in reversed(n.children))

    peel(node)
    return removed


def _help_image(node: Node) -> bool:
    return (
        node.tag == "a"
        and node.attrs.get("href", "").startswith("#")
        and not _label(node)
        and any(
            c.tag == "img" and re.search(r"\bhelp\b", c.attrs.get("alt", ""), re.I)
            for c in node.children
        )
    )


def _bar_kind(node: Node) -> str:
    if (node.tag not in {"ul", "ol"} and node.attrs.get("role") != "tablist") or not _only(
        node, {"a"}
    ):
        return ""
    links = _anchors(node)
    if node.attrs.get("role") == "tablist":
        # Same-page fragment tabs label panels (e.g. alternative code examples).
        return "tabs" if any(not a.attrs["href"].startswith("#") for a in links) else ""
    if any(
        {"download", "type"} & a.attrs.keys()
        or re.search(r"\.(?:pdf|epub|zip|docx?|xlsx?|csv)(?:[?#]|$)", a.attrs["href"], re.I)
        for a in links
    ):
        return ""
    labels = [_label(a).partition(":")[0] for a in links]
    if 1 <= len(links) <= 2 and (
        all({"next", "prev"} & set(a.attrs.get("rel", "").split()) for a in links)
        or labels == ["previous", "next"]
    ):
        return "pager"
    # An auxiliary fragment icon paired with a labelled destination in the same
    # item can identify a view bar, but only alongside a document pager.
    paired = sum(
        1
        for c in node.children
        if c.tag == "li"
        and len(anchors := _anchors(c)) == 2
        and _help_image(anchors[1])
        and _label(anchors[0])
    )
    labelled = sum(bool(_label(a)) for a in links)
    if labelled >= 2 and paired >= (1 if labelled <= 6 else 2):
        return "views"
    return ""


def _document_bars(leading: list[Node], rest: list[Node]) -> tuple[list[Node], bool, Node | None]:
    found = [(n, kind) for n in leading if (kind := _bar_kind(n))]
    pager = any(kind == "pager" for _, kind in found)
    bars = [n for n, kind in found if kind != "views" or pager]
    targets = {tuple(a.attrs["href"] for a in _anchors(n)) for n, kind in found if kind == "pager"}
    repeated = [
        n
        for n in rest
        if targets
        and _bar_kind(n) == "pager"
        and tuple(a.attrs["href"] for a in _anchors(n)) in targets
    ]
    bars.extend(repeated)
    if pager:
        # Some pagers share a single toolbar with local view/print options.
        pager_ids = {id(n) for n, kind in found if kind == "pager"}
        for node in leading:
            if node.tag != "div" or not _only(node, {"a"}):
                continue
            if not any(id(n) in pager_ids for n in walk(node)):
                continue
            for child in node.children:
                if child.tag != "ul":
                    continue
                hrefs = [a.attrs["href"] for a in _anchors(child)]
                if any(h.startswith("?") for h in hrefs) and all(
                    h.startswith(("#", "?")) for h in hrefs
                ):
                    bars.append(child)
    views = pager and any(kind in {"tabs", "views"} for _, kind in found)
    return bars, views, repeated[-1] if repeated else None


def _numbered_body(node: Node) -> bool:
    # A heading immediately followed by the numbered clauses identifies the
    # document itself among its edition notes, view controls and alternative formats.
    children = [c for c in node.children if c.tag in _HEADINGS or c.tag == "p"]
    return (
        len(children) >= 3
        and children[0].tag in _HEADINGS
        and children[1].tag == "p"
        and re.match(r"^\d+\s*\.?\s*[\u2014\u2013-]\s*\(1\)", _label(children[1])) is not None
        and children[2].tag == "p"
        and _label(children[2]).startswith("(2)")
    )


def _rewrite(node: Node, removed: set[int], replaced: dict[int, Node]) -> Node:
    if id(node) in replaced:
        return replaced[id(node)]
    return with_children(
        node, tuple(_rewrite(c, removed, replaced) for c in node.children if id(c) not in removed)
    )


def _navigation(bars: list[Node]) -> tuple[Node, ...]:
    unique: dict[str, Node] = {}
    for bar in bars:
        links = [a for a in _anchors(bar) if not _help_image(a) and _label(a)]
        # A short bar is useful as links at the end; a long menu belongs to the full view.
        if len(links) <= 6 and all(len(_label(a)) <= 48 for a in links):
            for a in links:
                unique.setdefault(
                    a.attrs["href"],
                    replace(a, children=(Node("#text", text=text_content(a).strip()),)),
                )
    if not unique:
        return ()
    return (
        Node("h2", children=(Node("#text", text="Document navigation"),)),
        Node("ul", children=tuple(Node("li", children=(a,)) for a in unique.values())),
    )


def _document_order(root: Node) -> tuple[list[Node], dict[int, int]]:
    """Preorder and exclusive subtree ends, stopping at embedded documents."""
    nodes: list[Node] = []
    ends: dict[int, int] = {}

    def visit(node: Node) -> None:
        if node.frame_url:
            return
        nodes.append(node)
        for child in node.children:
            visit(child)
        ends[id(node)] = len(nodes)

    visit(root)
    return nodes, ends


def _leading_body(nodes: list[Node], drop: set[int]) -> Node | None:
    bodies = [(i, n) for i, n in enumerate(nodes) if _numbered_body(n)]
    if len(bodies) != 1:
        return None
    start, body = bodies[0]
    before = nodes[:start]
    # Never move an operative-looking quotation ahead of an introduction or warning.
    # Edition notices carrying their own contextual help remain below the primary text.
    if any(
        n.tag == "p"
        and _label(n)
        and not _only(n, {"a"})
        and not any(_help_image(c) for c in walk(n))
        for n in before
    ):
        return None
    drop.update(id(n) for n in before if _help_image(n))
    drop.add(id(body))
    return body


def prune_page_chrome(root: Node, snapshot: PageSnapshot) -> tuple[Node, int]:
    nodes, ends = _document_order(root)
    policy = trailing_policy_row(nodes, ends, snapshot.final_url)
    if policy is not None:
        root = _rewrite(root, {id(policy)}, {})
        nodes, ends = _document_order(root)
    policy_count = int(policy is not None)
    headings = [i for i, n in enumerate(nodes) if n.tag == "h1" and _label(n)]
    if len(headings) != 1:
        return root, policy_count
    title = headings[0]
    heading = nodes[title]
    titles = re.split(r"\s+[|\u2013\u2014-]\s+", snapshot.title.casefold())
    if _label(heading) not in {snapshot.title.casefold(), *titles}:
        return root, policy_count
    # A page made of links or form labels has no independent prose body.
    prose = [
        i
        for i in range(title + 1, len(nodes))
        if nodes[i].tag == "p"
        and len(_label(nodes[i])) >= 80
        and not _only(nodes[i], {"a", "label"})
    ]
    if not prose:
        return root, policy_count
    prefix = [n for n in nodes[:title] if ends[id(n)] <= title]
    drop = {
        id(n) for n in prefix if _site_links(n, snapshot.final_url) or _empty_search(n, snapshot)
    }
    articles = [
        (i, ends[id(n)])
        for i, n in enumerate(nodes)
        if n.tag == "article" and i < prose[0] < ends[id(n)]
    ]
    if articles:
        start = articles[0][0]
        drop.update(
            id(n)
            for n in nodes[title + 1 : start]
            if ends[id(n)] <= start and _empty_search(n, snapshot)
        )
    trailing = {id(n) for n in nodes[ends[id(nodes[prose[-1]])] :]}
    beyond_article = {id(n) for n in nodes[articles[0][1] :]} if articles else set()
    drop.update(_trailing_footers(root, trailing | beyond_article, beyond_article))
    # Only page-level view links above the text and an exact repeat of their
    # pager belong at the end. Example tabs keep their position in the prose.
    bars, document_controls, end_bar = _document_bars(
        prefix + nodes[title + 1 : prose[0]], nodes[prose[0] :]
    )
    drop.update(id(n) for n in bars)
    body = _leading_body(nodes[title + 1 :], drop) if document_controls else None
    if not drop:
        return root, policy_count
    replaced = {id(heading): Node("div", children=(heading, body))} if body is not None else {}
    navigation = _navigation(bars)
    if end_bar and navigation:
        # Preserve the end of the chapter: formats and site notices after a
        # repeated pager must not become part of its final substantive section.
        drop.discard(id(end_bar))
        replaced[id(end_bar)] = Node("div", children=navigation)
        navigation = ()
    kept = _rewrite(root, drop, replaced)
    return with_children(kept, kept.children + navigation), len(drop) + policy_count
