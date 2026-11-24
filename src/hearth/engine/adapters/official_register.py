"""Federal Register full text from the HTML fragment named by a verified API record."""

from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from typing import TYPE_CHECKING

import httpx

from hearth.data_tree import exact_path
from hearth.engine.adapters import official_data, official_output
from hearth.engine.adapters.common import document, html_tree
from hearth.engine.adapters.official_urls import REGISTER, Record, target
from hearth.engine.adapters.official_view import SUMMARY_CHARS, record_view
from hearth.engine.content import ContentNode, plain
from hearth.engine.direct import RawResource
from hearth.engine.documents import stats
from hearth.engine.markdown import to_markdown
from hearth.engine.page_completeness import INCOMPLETE
from hearth.models import Document, ScrapeOptions
from hearth.read_focus import current_focus

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext

log = logging.getLogger(__name__)
_SUMMARY_RESERVE_S = 1.0
_NATIVE_FIELDS = "record_native_fields"
_PARTIAL = INCOMPLETE + "Full text was not read. Use the official published PDF link if available."
_FRAGMENT = {"preamble", "supplemental-info", "end-matter"}
_CHROME = {"fr-seal-block", "unprinted-element", "back"}


async def fetch_body(
    ctx: FetchContext, record: Record, raw: RawResource, headers: dict[str, str]
) -> None:
    try:
        endpoint = _body_url(record, raw, ctx.url)
        if endpoint is None or ctx.deadline - time.monotonic() <= _SUMMARY_RESERVE_S:
            return
        # The optional request shares the original endpoint host's service floor.
        # Keep time to render the record even when the body endpoint does not answer.
        async with ctx.companion_budget(float("inf"), reserve_s=_SUMMARY_RESERVE_S):
            await ctx.fetch(endpoint, headers=headers, one_hop=True)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        log.info("Federal Register full text unavailable: %s", type(exc).__name__)


def _body_url(record: Record, raw: RawResource, url: str) -> str | None:
    data = official_data.obj(raw.body)
    date = official_data.register_date(record, data, url)
    folder = date.replace("-", "/")
    expected = f"{REGISTER}/documents/full_text/html/{folder}/{record.key}.html"
    return expected if data.get("body_html_url") == expected else None


def _classes(node: ContentNode) -> set[str]:
    return set(node.attrs.get("class", "").split())


def _section(children: tuple[ContentNode, ...]) -> tuple[ContentNode, ...]:
    number = next((c for c in children if "sectno-reference" in _classes(c)), None)
    subject = next((c for c in children if "section-subject" in _classes(c)), None)
    if number is None or subject is None:
        return children
    # The publisher's codified section numbers and titles are adjacent divs.
    # Keep them together as headings so a section number works with section=.
    title = ContentNode("#text", text=f"{plain(number).strip()} {plain(subject).strip()}")
    return (
        ContentNode("h5", children=(title,)),
        *(c for c in children if c is not number and c is not subject),
    )


def _normalize(node: ContentNode) -> ContentNode | None:
    classes = _classes(node)
    if classes & _CHROME:
        return None
    children = tuple(
        part
        for child in node.children
        if (clean := _normalize(child)) is not None
        for part in _with_caption(clean)
    )
    tag = node.tag
    if re.fullmatch(r"h[1-5]", tag):
        # The citation title is the document's H1.
        tag = f"h{int(tag[1]) + 1}"
    if "section" in classes:
        children = _section(children)
    if "footnotes" in classes:
        children = (ContentNode("h2", children=(ContentNode("#text", "Footnotes"),)), *children)
    return (
        replace(node, tag=tag, children=children)
        if tag != node.tag
        or len(children) != len(node.children)
        or any(a is not b for a, b in zip(children, node.children, strict=True))
        else node
    )


def _with_caption(node: ContentNode) -> tuple[ContentNode, ...]:
    if node.tag != "table":
        return (node,)
    # The shared GFM emitter writes rows and column headers. A caption goes above them.
    return (
        *(replace(child, tag="p") for child in node.children if child.tag == "caption"),
        node,
    )


def _body(
    record: Record, url: str, raw: RawResource, companion: RawResource, options: ScrapeOptions
) -> Document:
    target_url = _body_url(record, raw, url)
    if companion.status != 200 or companion.url != target_url or companion.final_url != target_url:
        raise ValueError("Mismatched Federal Register body")
    # Publisher-hosted body_html is a fragment with structured tables and numbered notes.
    page_url = official_data.obj(raw.body)["html_url"]
    tree = html_tree(companion.body.decode("utf-8-sig"), page_url)
    if not any(_classes(child) & _FRAGMENT for child in tree.root.children):
        raise ValueError("Expected Federal Register document fragment")
    root = _normalize(tree.root)
    if root is None or not plain(root).strip():
        raise ValueError("Empty Federal Register document fragment")
    markdown = to_markdown(replace(tree, root=root), options)
    if not markdown.strip():
        raise ValueError("Empty Federal Register document text")
    return document(url, "", markdown, options, base_url=page_url)


def parse(
    url: str, record: Record, resources: tuple[RawResource, ...], options: ScrapeOptions
) -> Document:
    raw = resources[0]
    summary = official_output.render(
        url, record, raw, official_data.register(record, raw.body, url), options
    )
    meta = {SUMMARY_CHARS: str(len(summary.markdown))}
    if raw.url == url:
        meta[_NATIVE_FIELDS] = " ".join(
            key for key in official_data.obj(raw.body) if key.isidentifier()
        )
    if len(resources) > 1:
        try:
            body = _body(record, url, raw, resources[1], options)
        except (ValueError, RecursionError) as exc:
            log.info("Federal Register full text unreadable: %s", type(exc).__name__)
        else:
            markdown = f"{summary.markdown}\n\n{body.markdown}"
            links = tuple(dict.fromkeys((*summary.links, *body.links)))
            return summary.model_copy(
                update={
                    "markdown": markdown,
                    "links": links,
                    "stats": stats(markdown, links),
                    "meta": meta,
                }
            )
    return summary.model_copy(
        update={
            "meta": meta,
            "diagnostics": summary.diagnostics.model_copy(update={"warnings": (_PARTIAL,)}),
        }
    )


def stale_cached_read(doc: Document, options: ScrapeOptions) -> bool:
    # Cached records created before the full-text reader contain only the API summary.
    if not doc.ok or options.screenshots:
        return False
    if (view := record_view(doc)) is not None:
        # Exact JSON lookups on the native address still use the original payload.
        focus = current_focus.get()
        if focus is None or view.identifier(focus.query) or _NATIVE_FIELDS not in doc.meta:
            return False
        path = exact_path(focus.query)
        key = path[0] if path else focus.query
        return key in doc.meta[_NATIVE_FIELDS].split()
    return matches(doc.url)


def matches(url: str) -> bool:
    if not url.startswith(REGISTER + "/"):
        return False
    match = target(url)
    return bool(match and match.kind == "register")


def refresh_search_attachment(doc: Document) -> bool:
    if not doc.ok:
        return False
    view = record_view(doc)
    return not view.body if view is not None else matches(doc.url)
