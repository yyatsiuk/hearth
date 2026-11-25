"""Route already-fetched bytes; reused by offline evals."""

import re

from hearth.data_tree import parse
from hearth.engine.detect import detect
from hearth.engine.direct import JSON_ERROR_CAP, RawResource, content_kind
from hearth.engine.documents import stats
from hearth.engine.office import OfficeKind, office_kind, office_markdown
from hearth.engine.pdf import read_pdf, save_bytes
from hearth.models import BlockInfo, Diagnostics, Document


def decode_text(raw: RawResource) -> str:
    match = re.search(r'charset=["\']?([\w-]+)', raw.headers.get("content-type", ""), re.I)
    encoding = match[1] if match else "utf-8-sig"
    try:
        return raw.body.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return raw.body.decode("utf-8", errors="replace")


def _json_message(text: str, content_type: str) -> str | None:
    parsed = parse(text, "json")
    if parsed is None:
        return None
    (value,) = parsed
    candidates: tuple[object, ...]
    if isinstance(value, dict):
        # APIs use a string error, a nested error.message, or a problem-details object.
        error = value.get("error")
        nested = error if isinstance(error, dict) else {}
        problem = content_type.partition(";")[0].strip().lower() == "application/problem+json"
        candidates = (
            nested.get("detail"),
            nested.get("message"),
            value.get("detail"),
            value.get("message"),
            error,
            value.get("title") if problem else None,
        )
    else:
        candidates = (value,)
    for candidate in candidates:
        if isinstance(candidate, str):
            # The service's words appear in one evidence line, even with embedded controls.
            line = "".join(c if c.isprintable() else " " for c in candidate)
            if message := " ".join(line.split()):
                return message[:300] + "…" if len(message) > 300 else message
    return None


def from_raw(
    raw: RawResource, *, deadline: float | None = None, first_page: int = 1
) -> Document | None:
    kind = content_kind(raw.body, raw.headers.get("content-type", ""))
    text = decode_text(raw) if kind not in {"pdf", "binary"} else ""
    verdict = detect(
        raw.status,
        raw.headers,
        raw.final_url,
        "",
        text,
        "",
        requested_url=raw.url if kind != "html" else "",
    )
    base = Document(
        url=raw.url,
        final_url=raw.final_url,
        status=verdict.status,
        http_status=raw.status,
        tier="direct",
        fetched_at=raw.fetched_at,
        block=verdict.block,
        diagnostics=Diagnostics(warnings=verdict.warnings),
    )
    if verdict.status != "ok":
        if (
            kind == "json"
            and verdict.block
            and verdict.block.kind == "http_404"
            and len(raw.body) <= JSON_ERROR_CAP
            and (message := _json_message(text, raw.headers.get("content-type", "")))
        ):
            block = verdict.block.model_copy(
                update={
                    "evidence": f"JSON response: {message}",
                    "suggestion": "Review the request parameters against the service's message.",
                }
            )
            base = base.model_copy(update={"content_type": kind, "block": block})
        return base
    if kind == "html":
        return None
    if kind == "pdf":
        return read_pdf(raw, deadline=deadline, first_page=first_page)
    if kind == "binary" and (office := office_kind(raw)):
        return _office_document(raw, office, base)
    if kind == "binary":
        return base.model_copy(
            update={
                "status": "unsupported",
                "saved_path": str(save_bytes(raw, ".bin")),
                "block": BlockInfo(
                    kind="binary",
                    evidence="Unsupported binary content",
                    suggestion="Read the saved file with a suitable tool.",
                ),
            }
        )
    return base.model_copy(update={"markdown": text, "content_type": kind, "stats": stats(text)})


def _office_document(raw: RawResource, office: OfficeKind, base: Document) -> Document:
    try:
        text = office_markdown(raw, office)
    except Exception as exc:  # parser libraries raise their own types for damaged files
        return base.model_copy(
            update={
                "status": "unsupported",
                "content_type": "office",
                "saved_path": str(save_bytes(raw, f".{office}")),
                "block": BlockInfo(
                    kind="unreadable_office",
                    evidence=f"{office} could not be parsed ({type(exc).__name__})",
                    suggestion="Read the saved file with a suitable tool.",
                ),
            }
        )
    return base.model_copy(
        update={"markdown": text, "content_type": "office", "stats": stats(text)}
    )
