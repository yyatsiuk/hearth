"""Use the ordinary extractor without caching signed-in page content."""

import json
from dataclasses import replace

from hearth.connected_browser.identity import withhold_identity
from hearth.connected_browser.protocol import Capture
from hearth.engine.browser.closed_items import closed_note
from hearth.engine.detect.form_checks import visitor_check_prompt
from hearth.engine.detect.verdict import detect
from hearth.engine.document.assemble import from_snapshot, stats
from hearth.engine.extract.product.listing import listing_text
from hearth.engine.snapshot.editor_lines import join_editor_lines
from hearth.engine.snapshot.page import Node, PageSnapshot, decode_snapshot, walk
from hearth.engine.snapshot.split_grid import join_split_rows
from hearth.engine.snapshot.word_buttons import read_word_buttons
from hearth.models import Document, ScrapeOptions
from hearth.origin import normalize_origin

# A JSON string in Document.meta: a new model field would break running older clients.
# The text reply never renders meta wholesale, so only JSON output carries it.
TRACE_KEY = "connected_read_trace"

_SAFE_ATTRS = frozenset(
    [
        "id",
        "class",
        "role",
        "aria-hidden",
        "href",
        "src",
        "alt",
        "title",
        "lang",
        "colspan",
        "rowspan",
        "scope",
        "name",
        "property",
        "content",
        "rel",
    ]
)


_PRODUCT_ATTRS = _SAFE_ATTRS | {
    "itemprop",
    "itemtype",
    "itemscope",
    "datetime",
    "aria-label",
    "data-testid",
    "data-test",
    "data-feature-name",
    "data-automation-id",
    "data-component-type",
    "data-cy",
    "data-item-id",
    "hidden",
}


def _redact(node: Node, *, product: bool = False) -> tuple[Node, int]:
    # Form fields and editable regions can contain drafts/passwords, not article content.
    if (
        node.tag in {"input", "textarea", "select", "style"}
        or ("contenteditable" in node.attrs and node.attrs["contenteditable"] != "false")
        or (
            node.tag == "meta"
            and any(word in node.attrs.get("name", "").lower() for word in ("csrf", "token"))
        )
    ):
        return Node(tag="span"), int(node.tag not in {"script", "style"})
    if node.tag == "script":
        mime = node.attrs.get("type", "").lower().partition(";")[0].strip()
        if product and (
            mime == "application/ld+json"
            or (mime == "application/json" and node.attrs.get("id") == "__NEXT_DATA__")
        ):
            # Only the product parser sees this copy; never feed scripts to page output or metadata.
            return node, 0
        return Node(tag="span"), 0
    children = []
    omitted = 0
    changed = False
    for child in node.children:
        safe, count = _redact(child, product=product)
        children.append(safe)
        changed |= safe is not child
        omitted += count
    allowed = _PRODUCT_ATTRS if product else _SAFE_ATTRS
    if product and node.tag == "data":
        allowed = allowed | {"value"}
    if allowed.issuperset(node.attrs):
        return (replace(node, children=tuple(children)) if changed else node), omitted
    attrs = {k: v for k, v in node.attrs.items() if k in allowed}
    return replace(node, attrs=attrs, children=tuple(children)), omitted


def _challenge(snapshot: PageSnapshot, redacted: Node) -> Document | None:
    # Redaction removes form actions, input types and script elements. Use those
    # structural signals locally; report only the detector's verdict and public text.
    visible = " ".join(n.text for n in walk(redacted) if n.rect is not None)
    prompt = visitor_check_prompt(snapshot, visible)
    markers = " ".join(
        value
        for n in walk(snapshot.root)
        for key, value in n.attrs.items()
        if key in {"class", "id", "src"}
    )
    verdict = detect(
        snapshot.http_status,
        snapshot.headers,
        snapshot.final_url,
        snapshot.title,
        visible,
        markers,
        button_prompt=prompt,
    )
    if (
        verdict.status != "blocked"
        or not verdict.block
        or verdict.block.kind in {"http_403", "http_429", "refusal_page"}
    ):
        return None
    return Document(
        url=snapshot.url,
        final_url=snapshot.final_url,
        status=verdict.status,
        block=verdict.block,
        title=snapshot.title or None,
        http_status=snapshot.http_status,
        fetched_at=snapshot.captured_at,
        meta={"check_prompt": prompt} if prompt and verdict.block.kind == "waf_generic" else {},
    )


def _without_identity(snapshot: PageSnapshot) -> tuple[PageSnapshot, int]:
    # Fail closed: a page this step cannot clean is refused, never returned as captured.
    try:
        root, withheld = withhold_identity(snapshot.root, snapshot.final_url)
    except Exception as exc:
        raise ValueError("Connected identity redaction failed") from exc
    return replace(snapshot, root=root), withheld


def _trace_meta(capture: Capture) -> dict[str, str]:
    if capture.trace is None:
        return {}
    record = {"incomplete": capture.incomplete, **capture.trace.model_dump(mode="json")}
    return {TRACE_KEY: json.dumps(record, separators=(",", ":"))}


def document_from_capture(
    capture: Capture,
    options: ScrapeOptions,
    *,
    product_page: bool = False,
    listing: str | None = None,
) -> Document:
    documents = capture.snapshot.get("documents", [])
    if not isinstance(documents, list) or len(documents) != 1:
        raise ValueError("Connected reads capture exactly one document; frames are excluded")
    # The shared decoder flattens deep DOMs, losing form/editable ancestors. Refuse
    # before flattening so a private draft cannot become unmarked article text.
    if not isinstance(documents[0], dict) or not isinstance(documents[0].get("nodes"), dict):
        raise ValueError("Invalid snapshot document or nodes")
    parents = documents[0]["nodes"].get("parentIndex", [])
    if not isinstance(parents, list):
        raise ValueError("Invalid snapshot parent indices")
    depths: list[int] = []
    for index, parent in enumerate(parents):
        if not isinstance(parent, int) or parent < -1 or parent >= index:
            raise ValueError("Invalid snapshot parent index")
        depth = 0 if parent == -1 else depths[parent] + 1
        if depth > 127:
            raise ValueError("Connected snapshot nesting exceeds the redaction limit")
        depths.append(depth)
    content_type = capture.headers.get("content-type", "text/html").split(";", 1)[0].lower()
    if content_type not in {"text/html", "application/xhtml+xml"}:
        raise ValueError("Connected reads currently support HTML documents only")
    snapshot = decode_snapshot(
        capture.snapshot,
        url=capture.url,
        final_url=capture.final_url,
        http_status=capture.http_status,
        headers=capture.headers,
    )
    # Before every reader below: the signed-in user's name and saved places never reach them.
    snapshot, withheld = _without_identity(snapshot)
    root, omitted = _redact(snapshot.root)
    document = _challenge(snapshot, root)
    if document is None:
        product_root = _redact(snapshot.root, product=True)[0] if product_page else None
        document = from_snapshot(
            read_word_buttons(join_editor_lines(join_split_rows(replace(snapshot, root=root)))),
            options,
            product_root=product_root,
            include_selections=False,
        )
        if listing and document.ok:
            cards_root = _redact(snapshot.root, product=True)[0]
            markdown, links = listing_text(cards_root, normalize_origin(capture.final_url), listing)
            document = document.model_copy(
                update={
                    "markdown": markdown,
                    "links": links,
                    "stats": stats(markdown, links),
                    "meta": {},  # Catalog searches return only the cards and location.
                }
            )
    # The names come from the redacted page, and a signed-in page is never clicked.
    closed = closed_note(root) if document.ok and not listing else ""
    warnings = (
        *document.diagnostics.warnings,
        *([closed] if closed else []),
        "connected_browser_uncached",
        *([f"connected_browser_fields_omitted:{omitted}"] if omitted else []),
        *([f"connected_browser_identity_omitted:{withheld}"] if withheld else []),
        *(["connected_browser_incomplete"] if capture.incomplete else []),
        *(["connected_browser_frames_omitted"] if capture.frames_omitted else []),
    )
    return document.model_copy(
        update={
            "tier": "connected_browser",
            "meta": {**document.meta, **_trace_meta(capture)},
            "diagnostics": document.diagnostics.model_copy(
                update={
                    "egress": "connected_browser",
                    "warnings": warnings,
                }
            ),
        }
    )
