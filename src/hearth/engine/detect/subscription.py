"""Evidence that the article shown to this reader ends at a subscription boundary."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from hearth.engine.detect.constants import TEASER_UNITS
from hearth.engine.extract.article_body import is_article_body
from hearth.engine.extract.structured_data import ld_documents, ld_items, schema_types

if TYPE_CHECKING:
    from hearth.engine.snapshot.page import Node, PageSnapshot
    from hearth.models import Document
from hearth.engine.snapshot.dom import text_content
from hearth.text.links import clean_url

# Complete the whole label. A subscription link in the masthead is common on free pages.
_GATE = re.compile(
    r"(?:subscribe to (?:unlock|read) (?:this|the full) (?:article|story|post)"
    r"|this (?:post|article|story) is (?:only )?for (?:paid |paying )?subscribers(?: only)?"
    r"|this (?:article|story) continues for subscribers)[.!]?",
    re.I,
)
# A publisher can identify the excerpt before its opening paragraph, or put the
# subscription notice before the copyright and recommendations that follow it.
_PREVIEW_NOTICE = re.compile(
    r"you have a preview(?: view)? of this article while we are checking your access\.?"
    r"(?: when we have confirmed access, the full article content will load\.?)?"
    r"|continue reading (?:your|this) (?:article|story) with a "
    r"(?:[^.!?]{1,70} )?subscription[.!]?",
    re.I,
)
# Bloomberg's rendered body is blurred; the Post places its excerpt in teaser-content.
_CLIPPED = re.compile(
    r"(?:^|[\s_-])(?:(?:article|story|post|content)[_-]?(?:blur(?:red)?|truncated)"
    r"|(?:teaser|truncated)[_-]?(?:body|content|text))(?:$|[\s_-])",
    re.I,
)
# Restrict unfinished prose to a dangling connective or an ellipsis. Captions and brief
# announcements routinely omit a period.
_CUTOFF = re.compile(r"(?:\b(?:and|because|but|for|from|into|of|on|the|to|with)|…|\.\.\.)$", re.I)
_RESTRICTION = re.compile(
    r"(?:^|[\s_-])(?:gate|restricted[-_]content|upgrade[-_]cta)(?:$|[\s_-])", re.I
)
_OFFER = re.compile(
    r"\bsubscribe\b[^.!?]{0,80}\bfor full access\b"
    r"|\bto read this (?:story|article)\b[^.!?]{0,120}\bsubscribe\b",
    re.I,
)
# Some publishers end the excerpt with an explicit cut-off instead of paywall markup.
_ENDS = re.compile(
    r"(?:^|\n)\s*(?:this (?:article|story) continues for subscribers|"
    r"(?:the rest of this (?:article|story) is (?:available |reserved )?"
    r"(?:for|to) subscribers)(?: only)?)[.!]?\s*$",
    re.I,
)
_TIER = {"article:content_tier", "og:article:content_tier", "article_content_tier"}
SKIP_TAGS = {
    "nav",
    "footer",
    "header",
    "script",
    "style",
    "template",
    "noscript",
    "pre",
    "code",
    "blockquote",
    "q",
}


def _page_nodes(root: Node) -> Iterator[Node]:
    pending = [root]
    while pending:
        node = pending.pop()
        if node.frame_url or node.tag in {"iframe", "template", "noscript"}:
            continue
        yield node
        if node.tag not in {"style", "script"}:
            pending.extend(reversed(node.children))


def _paid(value: object) -> bool:
    return value is False or (isinstance(value, str) and value.lower() == "false")


def _own_article(item: Mapping[str, Any], url: str) -> bool:
    if not any(
        t.endswith("Article") or t in {"BlogPosting", "LiveBlogPosting"}
        for t in schema_types(item.get("@type"))
    ):
        return False
    # A graph can contain another story. An explicit article URL must identify this page.
    for key in ("url", "mainEntityOfPage", "@id"):
        value = item.get(key)
        if isinstance(value, dict):
            value = value.get("@id") or value.get("url")
        if isinstance(value, str) and value:
            target = clean_url(value, url)
            return bool(
                target and target.partition("#")[0].rstrip("/") == url.partition("#")[0].rstrip("/")
            )
    return True


def _declares_paid(snapshot: PageSnapshot, clipped: Node | None) -> bool:
    # If only a part is marked paid, its selector must name the excerpt we actually saw.
    selectors: set[str] = set()
    if clipped is not None:
        selectors.update("." + name for name in clipped.attrs.get("class", "").split())
        if element_id := clipped.attrs.get("id"):
            selectors.add("#" + element_id)
    for node in _page_nodes(snapshot.root):
        attrs = node.attrs
        if (
            node.tag == "meta"
            and (attrs.get("property") or attrs.get("name", "")).lower() in _TIER
            and attrs.get("content", "").lower() in {"metered", "paid", "premium", "locked"}
        ):
            return True
        if (
            node.tag != "script"
            or attrs.get("type", "").split(";")[0].strip().lower() != "application/ld+json"
        ):
            continue
        script = text_content(node)
        if "isAccessibleForFree" not in script:
            continue
        for data in ld_documents([script]):
            for item in ld_items(data):
                if not _own_article(item, snapshot.final_url):
                    continue
                if _paid(item.get("isAccessibleForFree")):
                    return True
                parts = item.get("hasPart", ())
                if any(
                    isinstance(part, dict)
                    and isinstance(selector := part.get("cssSelector"), str)
                    and selector in selectors
                    and _paid(part.get("isAccessibleForFree"))
                    for part in (parts if isinstance(parts, list) else [parts])
                ):
                    return True
    return False


def skipped(node: Node, skip: Collection[str] = SKIP_TAGS) -> bool:
    """Not the article's own visible text: furniture, hidden nodes, comments, embedded pages."""
    if node.tag in skip or node.frame_url or node.tag == "iframe":
        return True
    attrs, styles = node.attrs, node.styles
    if attrs and (
        attrs.get("id", "").lower() == "comments"
        or attrs.get("role") == "comment"
        or attrs.get("aria-hidden", "").lower() == "true"
        or "hidden" in attrs
    ):
        return True
    return bool(styles) and (
        styles.get("display") == "none"
        or styles.get("visibility") in {"hidden", "collapse"}
        or styles.get("opacity") == "0"
    )


def surface(root: Node) -> Iterator[tuple[Node, bool]]:
    """Visible page elements with their article scope. An embedded page has its own gates."""
    pending = [(root, False)]
    while pending:
        node, article = pending.pop()
        if skipped(node):
            continue
        article = article or node.tag == "article" or is_article_body(node)
        yield node, article
        if node.children:
            pending.extend((child, article) for child in node.children[::-1])


def _visible_text(node: Node) -> str:
    return " ".join(" ".join(n.text for n, _ in surface(node) if n.rect is not None).split())


def _missing_published_words(snapshot: PageSnapshot, read: int) -> bool:
    # The word count describes the entire article. Allow for editorial counting
    # differences: even the whole extracted page is at least 100 words and a third short.
    for node in _page_nodes(snapshot.root):
        if node.tag == "body":
            break
        if node.tag != "meta":
            continue
        name = node.attrs.get("property") or node.attrs.get("name", "")
        count = node.attrs.get("content", "").strip()
        if name.lower() == "article:word_count" and re.fullmatch(r"[0-9]{1,8}", count):
            total = int(count)
            return total - read >= 100 and 3 * read <= 2 * total
    return False


def subscription_preview(snapshot: PageSnapshot, read: int) -> bool:
    """An access notice at the boundary, or a paid declaration plus a visibly clipped body."""
    clipped = None
    last_paragraph = ""
    ends_at_gate = False
    titled_gate = snapshot.title.strip().lower() == "subscribe to read"
    for node, article in surface(snapshot.root):
        names = node.attrs.get("class", "") + " " + node.attrs.get("id", "")
        # A layout-less wrapper can own displayed children (the restricted block on
        # Stratechery). Confirm the access offer in the rendered text of that block.
        if (article or last_paragraph) and _RESTRICTION.search(names):
            offer = _visible_text(node)
            if _OFFER.search(offer) or _GATE.match(offer):
                return True
        if node.rect is None:
            continue
        if node.tag == "#text":
            if len(node.text) < 220 and _PREVIEW_NOTICE.fullmatch(" ".join(node.text.split())):
                return True
            if (
                (article or titled_gate)
                and len(node.text) < 160
                and _GATE.fullmatch(" ".join(node.text.split()))
            ):
                ends_at_gate = True
            continue
        # An installed script, a hidden comment wall or a link containing "paywall"
        # does not restrict the article (the two free Le Monde wire reports).
        if (
            read < TEASER_UNITS
            and node.tag in {"div", "section", "aside", "article", "body"}
            and "paywall" in names.lower()
            and "comment" not in names.lower()
        ):
            return True
        if article and node.tag == "p" and (paragraph := _visible_text(node)):
            # A notice can wrap the subscription name in a separate inline element.
            if len(paragraph) < 220 and _PREVIEW_NOTICE.fullmatch(paragraph):
                return True
            last_paragraph = paragraph
            ends_at_gate = False
        if article and node.tag in {"article", "section", "div", "p"} and _CLIPPED.search(names):
            clipped = node
    return ends_at_gate or (
        read < TEASER_UNITS
        and bool(
            clipped or _CUTOFF.search(last_paragraph) or _missing_published_words(snapshot, read)
        )
        and _declares_paid(snapshot, clipped)
    )


def shows_preview(document: Document) -> bool:
    """A reading marked as a preview, or one whose text ends by sending the reader to subscribe."""
    return "possible_paywall" in document.diagnostics.warnings or bool(
        _ENDS.search(document.markdown[-256:])
    )
