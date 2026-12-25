"""Lists of other stories and link menus that a news or blog page puts around its article.

"More from...", "Most popular", "Latest posts" and unmarked menus carry no navigation
semantics, and each headline brings a teaser with it, so link density alone keeps them
(measured 2026-11-17 on Scrapinghub's 181 archived articles: on 17 of the 25 pages where
under half of the returned text was the article, the largest extra block was such a list).

The rule applies only to a page that declares itself an article in its own markup. A
documentation index, a forum thread or a listing page is left alone: there the list is the
content.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from hearth.engine.extract.article_body import (
    declares_article,
    element_names,
    is_archive,
    is_article_body,
)
from hearth.engine.extract.edge_tables import has_column_headings
from hearth.engine.snapshot.dom import text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, walk
from hearth.text.links import clean_url

_INLINE = frozenset(
    [
        "#text",
        "a",
        "abbr",
        "b",
        "bdi",
        "bdo",
        "big",
        "br",
        "cite",
        "code",
        "del",
        "em",
        "font",
        "i",
        "img",
        "ins",
        "kbd",
        "label",
        "mark",
        "q",
        "s",
        "samp",
        "small",
        "span",
        "strike",
        "strong",
        "sub",
        "sup",
        "time",
        "tt",
        "u",
        "var",
        "wbr",
    ]
)
_CONTAINERS = frozenset(
    {"div", "section", "ul", "ol", "dl", "aside", "footer", "header", "nav", "table", "form", "p"}
)
# A list written into the text is the author's; a boxed module beside it is the site's.
_FLOW = frozenset({"ul", "ol", "dl", "table", "p"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_SUBHEADINGS = _HEADINGS - {"h1"}
_RELATED_POSTS = re.compile(
    r"\b(?:related|suggested|recommended)[-_]?(?:posts|stories|articles)(?:[-_]*(?:title|heading))?\b"
)
# Reader comments are kept: their authors link to profiles, which is no story list.
_COMMENTS = re.compile(r"comment|discussion|disqus|\brepl(?:y|ies)\b|conversation")
# A paragraph of the article, as opposed to a teaser line or a caption.
_PROSE_MIN = 80
# An article keeps at least this much prose once its lists are set aside.
_BODY_MIN = 300
# Lists more than this many times longer than the text beside them are the page (an awards
# roll, a catalogue with an introduction), not further reading: the longest further reading
# measured beside an article was eight times its text (Scrapinghub set), the roll 80 times.
_LISTS_PAGE = 12
_CARD_MAX_WORDS = 80
_PRICE = re.compile(r"[$\u20ac\u00a3\u00a5]\s?\d|\d\s?(?:usd|eur|gbp)\b", re.I)
# A headline is close to a sentence; a colleague, a service or a product has a name of a few
# words. Many sites declare og:type article on every page, so a team or service list is as
# likely there as "more stories". The middle headline must have this many words: five keeps
# such lists and costs 0.1 points of F1 on the development pages of a public benchmark
# (short titles of other posts stay), four kept none of them.
_MIN_HEADLINE = 5
_MIN_CARDS = 3
# "The method takes the following kinds of token:" and, under the list, another sentence of so
# many words: the list is a step in the author's text. A list of stories ends its block, whatever
# line announces it.
_INTRO_WORDS = 7
# A row of topic tags or a breadcrumb is the article's own; a site menu is longer
# (article-devto-eventloop, article-medium-airbnb).
_MIN_MENU_LINKS = 8
_MIN_MENU_WORDS = 20


@dataclass(frozen=True, slots=True)
class _Link:
    target: str
    words: int
    titled: bool  # the link is a heading, or holds one


@dataclass(slots=True)
class _Page:
    """The page being read, and what has been worked out for its nodes so far.

    The same blocks are measured at every level of nesting above them; each answer is
    kept by node, for this one pass over one tree.
    """

    url: str
    base: str
    key: str
    in_heading: frozenset[int]
    title: int | None
    words: dict[int, int] = field(default_factory=dict)
    links: dict[int, _Link | None] = field(default_factory=dict)
    cards: dict[int, str | None] = field(default_factory=dict)
    titles: dict[int, bool] = field(default_factory=dict)


def _title(root: Node, snapshot: PageSnapshot) -> int | None:
    """The heading that is the page's own title.

    Some sites set every headline of a story module as <h1> (ctvnews.ca had 33 on one
    article), so an <h1> alone does not mark the title: it is the one the document title
    repeats, or else the first.
    """
    headings = [node for node in walk(root) if node.tag == "h1"]
    named = " ".join(snapshot.title.split()).lower()
    for heading in headings:
        text = " ".join(text_content(heading).split()).lower()
        if len(text) >= 10 and text in named:
            return id(heading)
    return id(headings[0]) if headings else None


def _open(root: Node, snapshot: PageSnapshot, base: str) -> _Page:
    in_heading = {id(a) for h in walk(root) if h.tag in _HEADINGS for a in walk(h) if a.tag == "a"}
    url = snapshot.final_url
    return _Page(url, base, _page_key(url), frozenset(in_heading), _title(root, snapshot))


def _words(node: Node, page: _Page) -> int:
    count = page.words.get(id(node))
    if count is None:
        count = page.words[id(node)] = len(text_content(node).split())
    return count


def _is_inline(node: Node) -> bool:
    return node.tag in _INLINE and all(_is_inline(child) for child in node.children)


def _run_prose(run: list[Node]) -> int:
    text = "".join(text_content(node) for node in run).strip()
    if len(text) < _PROSE_MIN:
        return 0
    linked = sum(len(text_content(a)) for node in run for a in walk(node) if a.tag == "a")
    return len(text) if linked * 2 < len(text) else 0


def _prose(node: Node, skip: frozenset[int] = frozenset()) -> int:
    """Characters of running text under ``node``: unlinked lines of a paragraph's length."""
    if id(node) in skip or node.tag == "#text":
        return 0
    total = 0
    run: list[Node] = []
    for child in node.children:
        if _is_inline(child):
            run.append(child)
            continue
        total += _run_prose(run) + _prose(child, skip)
        run = []
    return total + _run_prose(run)


def prose_chars(node: Node) -> int:
    """Characters of running text under ``node``: unlinked lines of a paragraph's length."""
    return _prose(node)


def _page_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.hostname or ''}{parts.path.rstrip('/')}?{parts.query}"


def _site(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


def _same_site(first: str, second: str) -> bool:
    a, b = _site(first), _site(second)
    return bool(a) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def _link(anchor: Node, page: _Page) -> _Link | None:
    if id(anchor) in page.links:
        return page.links[id(anchor)]
    target = clean_url(anchor.attrs.get("href", ""), page.base)
    words = _words(anchor, page)
    link = None
    # A publisher-declared attachment is reading material, even when four linked forms
    # look like a list of headlines (USCIS I-9).
    mime = anchor.attrs.get("type", "").partition(";")[0].strip().lower()
    attachment = "download" in anchor.attrs or (
        mime.startswith("application/") and mime != "application/xhtml+xml"
    )
    if target and words and not attachment and _page_key(target) != page.key:
        titled = id(anchor) in page.in_heading or any(n.tag in _HEADINGS for n in walk(anchor))
        link = _Link(target, words, titled)
    page.links[id(anchor)] = link
    return link


def _links(node: Node, page: _Page) -> list[_Link]:
    """The links under ``node`` that have text and lead to another page."""
    found = (_link(anchor, page) for anchor in walk(node) if anchor.tag == "a")
    return [link for link in found if link]


def _has_title(node: Node, page: _Page) -> bool:
    held = page.titles.get(id(node))
    if held is None:
        held = page.titles[id(node)] = any(id(item) == page.title for item in walk(node))
    return held


def _card(node: Node, page: _Page) -> str | None:
    """The story a teaser card links to: one headline, and the card is mostly that headline."""
    if id(node) not in page.cards:
        page.cards[id(node)] = _read_card(node, page)
    return page.cards[id(node)]


def _read_card(node: Node, page: _Page) -> str | None:
    words = _words(node, page)
    if node.tag == "#text" or not 3 <= words <= _CARD_MAX_WORDS or _has_title(node, page):
        return None
    # A commenter's name is a linked heading too; a headline is longer
    # (article-aws-builders-jitter).
    headlines = [link for link in _links(node, page) if link.words >= 3]
    targets = {link.target for link in headlines}
    if len(targets) != 1:
        return None
    linked = sum(link.words for link in headlines)
    pictured = any(item.tag in {"img", "picture"} for item in walk(node))
    # A sentence of a digest links part of itself; a card is its headline, set as a heading,
    # beside a picture, or with little else (fde930b018, a "10 things today" article).
    share = 15 if pictured else 50
    if any(link.titled for link in headlines) or linked * 100 >= words * share:
        return next(iter(targets))
    return None


def _cards(node: Node, page: _Page) -> list[tuple[Node, str]]:
    found: list[tuple[Node, str]] = []
    for child in node.children:
        target = _card(child, page)
        if target:
            found.append((child, target))
        elif child.tag != "#text":
            found.extend(_cards(child, page))
    return found


def _offers(cards: list[tuple[Node, str]]) -> bool:
    """Whether most cards state a price: a price list or a catalogue, which no story has."""
    return 2 * sum(_PRICE.search(text_content(card)) is not None for card, _ in cards) > len(cards)


def _headline_words(cards: list[tuple[Node, str]], page: _Page) -> int:
    """The middle length, in words, of the cards' headlines."""
    lengths = sorted(
        max(link.words for link in _links(card, page) if link.target == target)
        for card, target in cards
    )
    return lengths[len(lengths) // 2]


def _story_list(node: Node, page: _Page) -> bool:
    cards = _cards(node, page)
    targets = {target for _, target in cards}
    if len(targets) < _MIN_CARDS or _has_title(node, page):
        return False
    own = sum(_same_site(target, page.url) for target in targets)
    in_cards = sum(_words(card, page) for card, _ in cards)
    if _offers(cards) or _headline_words(cards, page) < _MIN_HEADLINE:
        return False
    return (
        own * 5 >= len(targets) * 4
        and in_cards * 2 >= _words(node, page)
        and _prose(node, frozenset(id(card) for card, _ in cards)) < _BODY_MIN
    )


def _menu(node: Node, page: _Page) -> bool:
    text = text_content(node).strip()
    links = _links(node, page)
    targets = {link.target for link in links}
    if len(targets) < _MIN_MENU_LINKS or _has_title(node, page):
        return False
    # Further reading points away from the site; its menu points into it
    # (article-fowler-microservices).
    own = sum(_same_site(target, page.url) for target in targets)
    linked = sum(len(text_content(a).strip()) for a in walk(node) if a.tag == "a")
    return (
        own * 5 >= len(targets) * 4
        and sum(link.words for link in links) >= _MIN_MENU_WORDS
        and linked * 10 >= len(text) * 6
    )


def _may_contain_replies(node: Node) -> bool:
    if not node.attrs:  # every sign of replies is an attribute
        return False
    return bool(_COMMENTS.search(element_names(node))) or (
        node.attrs.get("role", "").strip().lower() in {"feed", "comment"}
        or "comment" in node.attrs.get("itemprop", "").lower().split()
        or node.attrs.get("itemtype", "").rstrip("/").endswith("/Comment")
    )


def _suggested_posts(node: Node, page: _Page) -> set[int]:
    """Mensagens reprints whole posts after a labeled heading, without headline links."""
    found: set[int] = set()
    for i, heading in enumerate(node.children):
        if heading.tag not in _SUBHEADINGS or not _RELATED_POSTS.search(element_names(heading)):
            continue
        posts: dict[str, int] = {}
        for index in range(i + 1, len(node.children)):
            child = node.children[index]
            if child.tag == "#text" and not child.text.strip():
                continue
            post_id = child.attrs.get("id", "")
            if (
                child.tag != "article"
                or not re.fullmatch(r"post-\d+", post_id)
                or _may_contain_replies(child)
                or _has_title(child, page)
                or post_id == node.attrs.get("id")
                or post_id in posts
            ):
                break
            posts[post_id] = id(child)
        if len(posts) >= 2:
            found.add(id(heading))
            found.update(posts.values())
    return found


def _data_table(node: Node) -> bool:
    """Whether ``node`` is a table that names its columns: its rows are records, not teasers."""
    return node.tag == "table" and has_column_headings(node)


def _sentence(node: Node) -> str:
    """The text of a paragraph without links that is long enough to be a sentence."""
    if node.tag != "p" or any(item.tag == "a" for item in walk(node)):
        return ""
    words = text_content(node).split()
    return " ".join(words) if len(words) >= _INTRO_WORDS else ""


def _sentence_lists(node: Node, page: _Page) -> tuple[Node, ...]:
    """The lists under ``node`` itself between a sentence that ends in a colon and another one,
    with fewer links as long as a headline than a story list has."""
    parts = [c for c in node.children if c.tag != "#text" or c.text.strip()]
    return tuple(
        item
        for before, item, after in zip(parts, parts[1:], parts[2:], strict=False)
        if item.tag in {"ul", "ol"} and _sentence(before).endswith(":") and _sentence(after)
        if sum(link.words >= _MIN_HEADLINE for link in _links(item, page)) < _MIN_CARDS
    )


def _written(node: Node, page: _Page) -> bool:
    """Whether nearly all links of a block are in such lists of the author's."""
    lists = [part for item in walk(node) for part in _sentence_lists(item, page)]
    inside = sum(len(_links(part, page)) for part in lists)
    return bool(lists) and len(_links(node, page)) - inside < _MIN_CARDS


def _listing(node: Node, page: _Page) -> bool:
    """Whether all of ``node`` may go: a story list or a menu that holds no table of records and
    is not the author's."""
    listed = _story_list(node, page) or _menu(node, page)
    return listed and not any(_data_table(item) for item in walk(node)) and not _written(node, page)


def _collect(node: Node, page: _Page, in_body: bool = False) -> frozenset[int]:
    """The largest blocks under ``node`` that are a story list or a menu."""
    found = _suggested_posts(node, page)
    written = {id(part) for part in _sentence_lists(node, page)}
    for child in node.children:
        if id(child) in found or child.tag == "#text" or _may_contain_replies(child):
            continue
        # A record that links to its own page has the shape of a teaser card.
        if _data_table(child):
            continue
        body = is_article_body(child)
        candidate = child.tag in _CONTAINERS and not body and not (in_body and child.tag in _FLOW)
        candidate = candidate and id(child) not in written
        if candidate and _listing(child, page):
            found.add(id(child))
        else:
            found |= _collect(child, page, in_body or body)
    return frozenset(found)


def _text_flow(node: Node) -> bool:
    """Whether ``node`` holds article paragraphs directly, so a list among them is in the text."""
    prose = 0
    run: list[Node] = []
    for child in node.children:
        if _is_inline(child):
            run.append(child)
            continue
        prose += _run_prose(run)
        run = []
        if child.tag in {"p", "blockquote", "pre"}:
            prose += _prose(child)
    return prose + _run_prose(run) >= _BODY_MIN


def _remove(node: Node, found: frozenset[int], title: int | None) -> tuple[Node, int]:
    in_flow = _text_flow(node)
    kept: list[Node] = []
    removed = 0
    for child in node.children:
        if id(child) in found and not (child.tag in _FLOW and in_flow):
            removed += 1
            # Reprinted posts include their own matched heading. Keep earlier headings.
            if child.tag not in _CONTAINERS:
                continue
            # The heading that introduced the list ("Most popular") goes with it.
            while kept and (
                (kept[-1].tag in _HEADINGS and id(kept[-1]) != title)
                or (kept[-1].tag == "#text" and not kept[-1].text.strip())
            ):
                removed += kept.pop().tag != "#text"
            continue
        if id(child) in found or child.tag == "#text":
            kept.append(child)
            continue
        pruned, count = _remove(child, found, title)
        kept.append(pruned)
        removed += count
    return with_children(node, tuple(kept)), removed


def prune_story_lists(root: Node, snapshot: PageSnapshot, base: str) -> tuple[Node, int]:
    """Drop the story lists and menus around an article; any other page is returned as is."""
    if not declares_article(snapshot.root) or is_archive(snapshot.root):
        return root, 0
    page = _open(root, snapshot, base)
    found = _collect(root, page)
    prose = _prose(root, found) if found else 0
    # Without a body beside them the lists are the page (a section front, a digest).
    if prose < _BODY_MIN:
        return root, 0
    listed = sum(len(text_content(node).strip()) for node in walk(root) if id(node) in found)
    return (root, 0) if listed > _LISTS_PAGE * prose else _remove(root, found, page.title)
