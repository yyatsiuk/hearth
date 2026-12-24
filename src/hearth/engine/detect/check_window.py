"""A vendor's check window that lies over a page whose content had not arrived.

The answer is HTTP 200 and the check comes up in the browser, so the menu and the footer stand
around it. The detector believes a vendor's marker only on a page that shows little text, and those
two are more: a shop's product page was served as "ok" with 70 words (2026-12-24). The window alone
proves nothing: under the same one another read of that page held all its 1,076 words.
"""

from collections.abc import Iterator

from hearth.engine.detect.facts import SUBSTANTIAL_UNITS
from hearth.engine.detect.verdict import detect
from hearth.engine.snapshot.page import Node, PageSnapshot
from hearth.models import BlockInfo, Document

_VENDORS = frozenset({"cloudflare_challenge", "datadome", "perimeterx", "akamai"})
# A window over the page leaves at most a scroll bar or a thin border free.
_COVERS = 0.8


def _covering(snapshot: PageSnapshot) -> Iterator[Node]:
    """The shown elements that lie over the page and cover the window."""
    width, height = snapshot.viewport
    pending = [(snapshot.root, False)]
    while pending:
        node, over = pending.pop()
        styles = node.styles
        if styles.get("opacity") == "0" or styles.get("display") == "none":
            continue
        over = over or styles.get("position") in {"fixed", "absolute"}
        if (
            over
            and (rect := node.rect)
            and styles.get("visibility") not in {"hidden", "collapse"}
            and min(rect.width, width) * min(rect.height, height) >= _COVERS * width * height
        ):
            yield node
        pending.extend((child, over) for child in node.children)


def behind_check(document: Document, snapshot: PageSnapshot) -> Document:
    """The document, or the refusal when a check window covers the page and little was read."""
    words = document.stats.words
    if not document.ok or words >= SUBSTANTIAL_UNITS:
        return document
    for node in _covering(snapshot):
        if not node.attrs:
            continue
        # The detector's own markers, asked about this one element as if it were the page.
        marks = " ".join(node.attrs.values())
        block = detect(200, {}, snapshot.final_url, "", "", marks, rendered=True).block
        if block is not None and block.kind in _VENDORS:
            return _refused(document, block, words)
    return document


def _refused(document: Document, block: BlockInfo, words: int) -> Document:
    evidence = f"A {block.kind} check window covers the page; {words} words were read under it"
    return Document(
        url=document.url,
        final_url=document.final_url,
        status="blocked",
        block=block.model_copy(update={"evidence": evidence}),
        title=document.title,
        http_status=document.http_status,
        fetched_at=document.fetched_at,
        tier=document.tier,
        diagnostics=document.diagnostics,
    )
