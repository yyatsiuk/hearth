"""Route already-fetched bytes; reused by offline evals."""

import mimetypes
import re
from urllib.parse import urlsplit

from hearth.engine.content import content_units
from hearth.engine.detect.verdict import detect
from hearth.engine.direct import unfinished
from hearth.engine.direct.client import JSON_ERROR_CAP, RawResource, content_kind
from hearth.engine.document.assemble import stats
from hearth.engine.office.reader import OfficeKind, OfficeTooLarge, office_kind, office_markdown
from hearth.engine.pdf import image_file
from hearth.engine.pdf.reader import read_pdf, save_bytes
from hearth.engine.table.column_errors import column_step
from hearth.engine.table.delimited import Declared, declaration, declared, delimited
from hearth.models import BlockInfo, Diagnostics, Document
from hearth.reading.focus import reply_chars, searching_pdf
from hearth.reading.page_pictures import file_picture
from hearth.structured.tree import compact, parse

# The 2xx statuses whose defined meaning is an empty body: 204 is success with no content
# (RFC 9110 15.3.5) and 202 is "accepted, not done" (15.3.3).
NO_CONTENT_STATUSES = frozenset({202, 204})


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


def _error_reply(raw: RawResource, kind: str, text: str) -> str | None:
    """Status, address and the service's own words for an API error with a JSON or no body.

    NHTSA answered a model year without recalls with HTTP 400 and a 66-byte JSON body that
    the reply hid, so "no records" and "bad request" looked the same (2026-11-25 run).
    """
    where = f"HTTP {raw.status} from {raw.final_url}"
    if not raw.body.strip():
        return f"{where} with an empty body"
    if kind != "json" or len(raw.body) > JSON_ERROR_CAP:
        return None
    if message := _json_message(text, raw.headers.get("content-type", "")):
        return f"{where}. JSON response: {message}"
    parsed = parse(text, "json")
    if parsed is None:
        return None
    body = compact(parsed[0])
    return f"{where}. JSON body: " + (body[:300] + "…" if len(body) > 300 else body)


def _no_content(raw: RawResource, base: Document) -> Document:
    """The read succeeded and is empty: a note says so, and no error or block is raised."""
    warnings = (*base.diagnostics.warnings, f"http_{raw.status}_no_content")
    return base.model_copy(
        update={"content_type": "text", "diagnostics": Diagnostics(warnings=warnings)}
    )


def from_raw(  # noqa: PLR0911 - one return for each kind of response
    raw: RawResource, *, deadline: float | None = None, first_page: int = 1, keep: bool = True
) -> Document | None:
    pictured = image_file.is_picture(raw.body)
    kind = "binary" if pictured else content_kind(raw.body, raw.headers.get("content-type", ""))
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
    if base.ok and raw.status in NO_CONTENT_STATUSES and not raw.body:
        return _no_content(raw, base)
    if base.ok and 200 <= raw.status < 300 and not raw.body:
        base = base.model_copy(
            update={
                "status": "error",
                "block": BlockInfo(
                    kind="empty_body",
                    evidence=f"The server returned HTTP {raw.status} with an empty body.",
                    suggestion="Use another address if you need page content.",
                ),
            }
        )
    if not base.ok:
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
        elif (
            verdict.block
            and verdict.block.kind == "http_error"
            and (evidence := _error_reply(raw, kind, text))
        ):
            step = (
                verdict.block.suggestion
                if raw.status >= 500
                else (
                    "The service gave no reason, so this does not show that no records exist. "
                    "Check the request's parameters."
                    if not raw.body.strip()
                    else column_step(raw.final_url, evidence)
                    or "Its status reports a failed request; check the request's parameters "
                    "against the service's own reply."
                )
            )
            block = verdict.block.model_copy(update={"evidence": evidence, "suggestion": step})
            base = base.model_copy(update={"block": block})
        return base
    if kind == "html":
        return None
    if kind == "pdf":
        # A read with a query searches past the page window (pdf.py, PDF_PAGE_CAP).
        document = read_pdf(
            raw,
            deadline=deadline,
            first_page=first_page,
            searching=searching_pdf(),
            shown=reply_chars.get(),
            keep=keep,
        )
        return document if raw.missing is None else unfinished.reading(raw, document)
    if pictured:
        return _picture_document(raw, base, deadline)
    if kind == "binary" and (office := office_kind(raw)):
        return _office_document(raw, office, base)
    if kind == "binary" and (table := _table_text(raw)) is not None:
        kind, text = "text", table
    if kind == "binary":
        return base.model_copy(
            update={
                "status": "unsupported",
                "saved_path": str(save_bytes(raw, _suffix(raw))),
                "block": BlockInfo(
                    kind="binary",
                    evidence="Unsupported binary content",
                    suggestion="Read the saved file with a suitable tool.",
                ),
            }
        )
    counted = stats(text)
    if kind == "json":
        counted = counted.model_copy(update={"words": json_words(text)})
    update: dict[str, object] = {"markdown": text, "content_type": kind, "stats": counted}
    layout = _layout(raw)
    if kind == "text" and delimited(text, declared_csv=_declared(raw), header=layout.header):
        # A query on it selects rows, as on a .csv download (router.py, table_text.py). The
        # reading keeps what the server said of its layout: tabs, no header line.
        update["meta"] = {**base.meta, "delimited": "true", **layout.meta()}
    return base.model_copy(update=update)


def _declared(raw: RawResource) -> bool:
    return declared(raw.headers.get("content-type", ""), raw.headers.get("content-disposition", ""))


def _layout(raw: RawResource) -> Declared:
    return declaration(
        raw.headers.get("content-type", ""),
        raw.headers.get("content-disposition", ""),
        urlsplit(raw.final_url).path,
    )


def _table_text(raw: RawResource) -> str | None:
    """A CSV body served with a binary media type, as text; None for anything else."""
    if b"\0" in raw.body[:65536]:
        return None
    for codec in ("utf-8-sig", "cp1252"):
        try:
            text = raw.body.decode(codec)
        except UnicodeDecodeError:
            continue
        return (
            text
            if delimited(text, declared_csv=_declared(raw), header=_layout(raw).header)
            else None
        )
    return None


# Minified JSON has spaces only inside its strings: Crossref's two-record answer of 1,075
# characters counted 20 words (2026-11-26 brief, case 3).
_JSON_SYNTAX = re.compile(r'"\s*:|[{}\[\],"]')


def json_words(text: str) -> int:
    """Words of a JSON body's keys and values, its punctuation read as spaces."""
    return content_units(_JSON_SYNTAX.sub(" ", text))


def _suffix(raw: RawResource) -> str:
    """An image keeps its extension, so that another tool can open the saved file."""
    media_type = raw.headers.get("content-type", "").partition(";")[0].strip().lower()
    extension = mimetypes.guess_extension(media_type) if media_type.startswith("image/") else None
    return extension or ".bin"


def _picture_document(raw: RawResource, base: Document, deadline: float | None) -> Document:
    try:
        found = image_file.read(raw, deadline)
    except image_file.Unreadable as exc:
        return base.model_copy(
            update={
                "status": "unsupported",
                "saved_path": str(save_bytes(raw, _suffix(raw))),
                "block": BlockInfo(
                    kind="unreadable_picture",
                    evidence=str(exc),
                    suggestion="Read the saved file with a suitable tool.",
                ),
            }
        )
    note = f"; {found.note}" if found.note else ""
    size = f"{max(1, round(len(raw.body) / 1024)):,} KB"
    facts = f"{found.format} picture, {found.width}x{found.height} pixels, {size}{note}."
    if found.text is None:
        said = [found.without]
    elif found.text:
        said = ["Text recognised in it by OCR, which can make mistakes:", found.text]
    else:
        said = ["No text was recognised in it."]
    if (holder := file_picture.get()) is None:  # A batch or evidence read: text alone.
        said.append("To see the picture, scrape this address on its own.")
    else:
        holder.body, holder.url, holder.storable = found.jpeg, raw.url, raw.storable
        holder.width, holder.height = found.shown
    text = "\n\n".join([facts, *said])
    return base.model_copy(
        update={
            "markdown": text,
            "content_type": "text",
            "stats": stats(text),
            # A marked reading is not cached: the cache would keep the text without the picture.
            "meta": {**base.meta, "picture": found.format},
        }
    )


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
                    evidence=(
                        f"{exc}, so it was not read"
                        if isinstance(exc, OfficeTooLarge)
                        else f"{office} could not be parsed ({type(exc).__name__})"
                    ),
                    suggestion="Read the saved file with a suitable tool.",
                ),
            }
        )
    return base.model_copy(
        update={
            "markdown": text,
            "content_type": "office",
            "stats": stats(text),
            # "xlsx" marks a workbook whose bytes are kept for row queries (ladder/open_reads.py),
            # which XLS and ODS files are read as too.
            "meta": {**base.meta, "workbook": "xlsx"}
            if office in {"xlsx", "xls", "ods"}
            else base.meta,
        }
    )
