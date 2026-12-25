"""Recognize publisher navigation and widgets outside a title-matched story."""

import re
from collections.abc import Iterator
from urllib.parse import parse_qsl, urlsplit

from hearth.engine.extract.article_body import is_article_body, site_names
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.text.links import clean_url

_CONTAINERS = {"div", "section", "ul", "ol", "header", "aside", "li", "form"}
_WORDS = re.compile(r"[\W_]+")
_WIDGET = re.compile(r"widget(?:_\w+|-\d+)$")
_MENU = {"navbar", "nav", "menu", "navigation", "sitenav", "footer"}
_ARCHIVE_KEYS = {"cat", "category", "tag", "month", "year", "y"}
_KEEP = {
    "comments",
    "comment-list",
    "comments-area",
    "discussion",
    "references",
    "bibliography",
    "footnotes",
    "endnotes",
}


def _title(text: str) -> str:
    return _WORDS.sub(" ", text.casefold()).strip()


def _headlines(node: Node, titles: set[str]) -> Iterator[tuple[Node, ...]]:
    if node.frame_url:
        return
    if node.tag in {"h1", "h2", "p"} and _title(text_content(node)) in titles:
        yield (node,)
    for child in node.children:
        for path in _headlines(child, titles):
            yield (node, *path)


def _published_titles(root: Node) -> set[str]:
    # Legacy templates can place metadata directly in the body (Jerusalem Post).
    # Ignore metadata inside embeds and article content.
    pending = [root]
    while pending:
        node = pending.pop()
        if node.tag == "meta" and node.attrs.get("property", "").lower() == "og:title":
            title = node.attrs.get("content", "")
            headline = re.split(r"\s+[|\u2013\u2014-]\s+", title, maxsplit=1)[0]
            return {value for s in (title, headline) if len(value := _title(s)) >= 12}
        if not node.frame_url and node.tag in {"#document", "html", "head", "body"}:
            pending.extend(reversed(node.children))
    return set()


def _story_path(root: Node, snapshot: PageSnapshot) -> tuple[Node, ...]:
    # Older news templates use a styled paragraph for the headline. Match the publisher's
    # title and require a separate stretch of prose before treating siblings as peripheral.
    titles = _published_titles(snapshot.root)
    if not titles:
        return ()
    paths = _headlines(root, titles)
    path = next(paths, ())
    if not path or next(paths, None) is not None:
        return ()
    for index in range(len(path) - 2, -1, -1):
        region = path[index]
        if region.tag in {"html", "body", "#document"}:
            break
        if any(
            n is not path[-1]
            and n.tag in {"p", "div", "section"}
            and any(c.tag == "#text" and len(c.text.strip()) >= 90 for c in n.children)
            for n in walk(region)
        ):
            for outer, node in enumerate(path[:index]):
                if node.tag == "article" or is_article_body(node):
                    return path[: outer + 1]
            return path[: index + 1]
    return ()


def _preserve(node: Node) -> bool:
    tokens = (node.attrs.get("id", "") + " " + node.attrs.get("class", "")).lower().split()
    return bool(
        node.frame_url
        or node.tag in {"article", "pre", "code", "math", "table", "figure", "details"}
        or node.attrs.get("role", "")
        in {"comment", "feed", "doc-bibliography", "doc-endnotes", "doc-footnote"}
        or is_article_body(node)
        or "comment" in node.attrs.get("itemprop", "").lower().split()
        or _KEEP.intersection(tokens)
        or (
            node.tag in {"h2", "h3", "h4"}
            and _title(text_content(node))
            in {"sources", "references", "further reading", "footnotes"}
        )
    )


def _widget(node: Node) -> bool:
    return any(_WIDGET.fullmatch(name) for name in node.attrs.get("class", "").split())


def _modal(node: Node) -> bool:
    return bool(
        {"modal", "modal-window", "modalwindow"}.intersection(
            node.attrs.get("class", "").lower().split()
        )
    )


def _split(node: Node, *, site: bool = False) -> set[str]:
    """The words of an id and a class; with `site`, without the name of a method called "menu"."""
    named = node.attrs.get("class", "") + " " + node.attrs.get("id", "")
    return set(_WORDS.split((site_names(node, named) if site else named).casefold()))


def _link_block(node: Node, words: set[str], base: str, widget: bool) -> bool:
    menu = bool(words & _MENU)
    ticker = {"breaking", "news"} <= words
    # Date archives and tag clouds sometimes contain only unmarked filter links.
    if not (widget or menu or ticker) and sum(c.tag in {"a", "li"} for c in node.children) < 8:
        return False
    links = [
        n for n in walk(node) if n.tag == "a" and n.attrs.get("href") and text_content(n).strip()
    ]
    if len(links) < 3:
        return False
    length = len(text_content(node).strip())
    linked = sum(len(text_content(n).strip()) for n in links)
    if widget and linked >= length * 0.4:
        return True
    host = urlsplit(base).hostname
    targets = set()
    has_external = False
    for link in links:
        href = link.attrs.get("href", "").strip()
        if href and not href.startswith("#"):
            url = clean_url(href, base)
            if url:
                if urlsplit(url).hostname == host:
                    targets.add(url)
                else:
                    has_external = True
    if menu and linked >= length * 0.5 and len(targets) >= 4 and _split(node, site=True) & _MENU:
        return True
    if ticker and len(targets) >= 4 and sum(n.tag == "li" for n in walk(node)) >= 4:
        return True
    return (
        not has_external
        and len(targets) >= 8
        and all(
            any(k in _ARCHIVE_KEYS for k, _ in parse_qsl(urlsplit(url).query)) for url in targets
        )
        and linked >= length * 0.5
    )


def _footer_notice(node: Node, words: set[str]) -> bool:
    if (
        "footer" not in words
        or words & {"post", "entry", "article", "story", "comment"}
        or any(c.tag not in {"#text", "a", "span", "br"} for c in node.children)
    ):
        return False
    text = text_content(node).strip().casefold()
    # Only a contact/copyright notice. An enclosing footer can also hold a disclosure.
    return ("customer service" in text[:90] and ("contact" in text or text.startswith("©"))) or (
        "copyright" in words and text.startswith(("copyright", "©"))
    )


def _shell(node: Node, widgets: bool, modals: bool, base: str) -> bool:
    if node.tag not in _CONTAINERS:
        return False
    words = _split(node)
    account_dialog = (
        modals
        and _modal(node)
        and bool(
            words
            & {
                "register",
                "registration",
                "account",
                "auth",
                "login",
                "password",
                "logout",
                "rules",
            }
        )
    )
    return (
        account_dialog
        or _footer_notice(node, words)
        or _link_block(node, words, base, widgets and _widget(node))
    )


def _prune(node: Node, story: Node, spine: set[int], base: str) -> tuple[Node, int]:
    removed = 0
    children: list[Node] = []
    if not node.children:
        return node, 0
    widgets = sum(_widget(c) for c in node.children) >= 2
    modals = sum(_modal(c) for c in node.children) >= 2
    for child in node.children:
        if child is story or child.frame_url:
            children.append(child)
            continue
        if id(child) not in spine:
            if _preserve(child):
                children.append(child)
                continue
            if _shell(child, widgets, modals, base) and not any(_preserve(n) for n in walk(child)):
                removed += 1
                continue
        kept, count = _prune(child, story, spine, base)
        children.append(kept)
        removed += count
    return with_children(node, tuple(children)), removed


def prune_article_chrome(root: Node, snapshot: PageSnapshot, base: str) -> tuple[Node, int]:
    path = _story_path(root, snapshot)
    if not path or path[-1] is root:
        return root, 0
    return _prune(root, path[-1], {id(n) for n in path}, base)
