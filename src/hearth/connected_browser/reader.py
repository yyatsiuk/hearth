"""Use the ordinary extractor without caching signed-in page content."""

from dataclasses import replace

from hearth.connected_browser.protocol import Capture
from hearth.engine.detect import detect
from hearth.engine.documents import from_snapshot
from hearth.engine.form_checks import visitor_check_prompt
from hearth.engine.snapshot import Node, PageSnapshot, decode_snapshot, walk
from hearth.models import Document, ScrapeOptions

_SAFE_ATTRS = frozenset(
    [
        "id",
        "class",
        "role",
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


def _redact(node: Node) -> tuple[Node, int]:
    # Form fields and editable regions can contain drafts/passwords, not article content.
    if (
        node.tag in {"input", "textarea", "select", "script", "style"}
        or ("contenteditable" in node.attrs and node.attrs["contenteditable"] != "false")
        or (
            node.tag == "meta"
            and any(word in node.attrs.get("name", "").lower() for word in ("csrf", "token"))
        )
    ):
        return Node(tag="span"), int(node.tag not in {"script", "style"})
    children = []
    omitted = 0
    changed = False
    for child in node.children:
        safe, count = _redact(child)
        children.append(safe)
        changed |= safe is not child
        omitted += count
    if _SAFE_ATTRS.issuperset(node.attrs):
        return (replace(node, children=tuple(children)) if changed else node), omitted
    attrs = {k: v for k, v in node.attrs.items() if k in _SAFE_ATTRS}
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
        or verdict.block.kind in {"http_403", "http_429"}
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


def document_from_capture(capture: Capture, options: ScrapeOptions) -> Document:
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
    root, omitted = _redact(snapshot.root)
    document = _challenge(snapshot, root) or from_snapshot(replace(snapshot, root=root), options)
    warnings = (
        *document.diagnostics.warnings,
        "connected_browser_uncached",
        *([f"connected_browser_fields_omitted:{omitted}"] if omitted else []),
        *(["connected_browser_incomplete"] if capture.incomplete else []),
        *(["connected_browser_frames_omitted"] if capture.frames_omitted else []),
    )
    return document.model_copy(
        update={
            "tier": "connected_browser",
            "diagnostics": document.diagnostics.model_copy(
                update={
                    "egress": "connected_browser",
                    "warnings": warnings,
                }
            ),
        }
    )
