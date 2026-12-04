"""Word, PowerPoint and Excel files as Markdown: reports, decks and spreadsheets agents can read.

Word keeps headings, lists, links and tables through hearth's HTML-to-Markdown emitter;
each slide becomes a section with its tables and speaker notes; each sheet becomes a table.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterable, Sequence
from datetime import datetime, time
from typing import Any, Literal

from hearth.raw_resource import RawResource

OfficeKind = Literal["docx", "pptx", "xlsx"]

_TYPES: dict[str, OfficeKind] = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}
_PARTS: dict[str, OfficeKind] = {
    "word/document.xml": "docx",
    "ppt/presentation.xml": "pptx",
    "xl/workbook.xml": "xlsx",
}
# A spreadsheet can hold a million rows; agents need its shape and its first screens.
MAX_ROWS = 200
MAX_COLUMNS = 30


# A small file can inflate enormously (an 18 KB .docx cost 17 s and 479 MB in a worker thread
# that the read deadline cannot stop), so every archive is measured before a parser sees it.
# The attacks measured so far ran at 300:1 or more; real OOXML is usually under 15:1, so a
# member that is large and compresses past MAX_RATIO is refused whatever its size. Absolute caps
# bound what is left: a stored part has ratio 1 and would still reach the parser. Worksheets
# stream and stop after MAX_ROWS, so they are exempt from the ratio and held only by MAX_SHEET.
MAX_MEMBERS = 4096
RATIO_FLOOR = 1024**2  # a member this small cannot cost much, whatever its ratio
MAX_RATIO = 100
MAX_PART_BYTES = 64 * 1024**2
MAX_TOTAL_BYTES = 256 * 1024**2
MAX_SHEET_BYTES = 768 * 1024**2


class OfficeTooLarge(ValueError):
    """The archive would inflate past a cap; the message says which and by how much."""


def check_expansion(body: bytes, kind: OfficeKind) -> None:
    """Refuse a package by its declared sizes before any parser inflates it.

    A zip reader never returns more bytes than a member's declared size, so these headers bound
    what the parsers can be handed. Raises `zipfile.BadZipFile` for a damaged archive.
    """
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = archive.infolist()
    mb = 1024**2
    if len(members) > MAX_MEMBERS:
        raise OfficeTooLarge(f"{kind} has {len(members):,} members (the cap is {MAX_MEMBERS:,})")
    sheets = [m for m in members if kind == "xlsx" and m.filename.startswith("xl/worksheets/")]
    parts = [m for m in members if m not in sheets]
    for member in parts:
        size = member.file_size
        if size > RATIO_FLOOR and size > MAX_RATIO * max(member.compress_size, 1):
            raise OfficeTooLarge(
                f"{kind} member {member.filename} expands {size // max(member.compress_size, 1)}"
                f" times to {size // mb} MB (the cap is {MAX_RATIO} times)"
            )
        if size > MAX_PART_BYTES:
            raise OfficeTooLarge(
                f"{kind} member {member.filename} expands to {size // mb} MB "
                f"(the cap is {MAX_PART_BYTES // mb} MB per member)"
            )
    total = sum(m.file_size for m in parts)
    if total > MAX_TOTAL_BYTES:
        raise OfficeTooLarge(
            f"{kind} expands to {total // mb} MB (the cap is {MAX_TOTAL_BYTES // mb} MB)"
        )
    if sum(m.file_size for m in sheets) > MAX_SHEET_BYTES:
        raise OfficeTooLarge(f"{kind} sheets expand past {MAX_SHEET_BYTES // mb} MB")


def office_kind(raw: RawResource) -> OfficeKind | None:
    content_type = raw.headers.get("content-type", "").lower().split(";")[0].strip()
    if content_type in _TYPES:
        return _TYPES[content_type]
    if not raw.body.startswith(b"PK\x03\x04"):
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(raw.body)) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile:
        return None
    return next((kind for part, kind in _PARTS.items() if part in names), None)


def _cell(value: object) -> str:
    if isinstance(value, datetime) and value.time() == time():
        value = value.date()  # spreadsheets store dates as midnight timestamps
    text = "" if value is None else str(value)
    return " ".join(text.split()).replace("|", "\\|")


def cell(value: object) -> str:
    """One cell's text as a table shows it: dates without midnight, whitespace collapsed."""
    return _cell(value)


def table(rows: Sequence[Sequence[object]]) -> str:
    """A GitHub table; the first row is the header."""
    width = max((len(row) for row in rows), default=0)
    if not width:
        return ""
    padded = [[_cell(value) for value in row] + [""] * (width - len(row)) for row in rows]
    lines = ["| " + " | ".join(padded[0]) + " |", "|" + "---|" * width]
    lines += ["| " + " | ".join(row) + " |" for row in padded[1:]]
    return "\n".join(lines)


def docx_markdown(body: bytes, base: str) -> str:
    import mammoth  # noqa: PLC0415 - large optional parsers load only for these files

    from hearth.engine.html import html_markdown  # noqa: PLC0415 - only Word renders HTML

    # Word's Title and Subtitle styles are the document's headings in practice.
    styles = "p[style-name='Title'] => h1:fresh\np[style-name='Subtitle'] => h2:fresh"
    html = mammoth.convert_to_html(io.BytesIO(body), style_map=styles).value
    return html_markdown(html, base)


def _slide_lines(slide: Any) -> list[str]:
    lines: list[str] = []
    for shape in slide.shapes:
        if shape == slide.shapes.title:
            continue
        if getattr(shape, "has_table", False) and shape.has_table:
            rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
            lines += ["", table(rows), ""]
        elif getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            for paragraph in shape.text_frame.paragraphs:
                text = " ".join("".join(run.text for run in paragraph.runs).split())
                if text:
                    lines.append("  " * paragraph.level + "- " + text)
    return lines


def pptx_markdown(body: bytes) -> str:
    from pptx import Presentation  # noqa: PLC0415

    deck = Presentation(io.BytesIO(body))
    sections = []
    for number, slide in enumerate(deck.slides, 1):
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""
        lines = [f"## Slide {number}" + (f": {title}" if title else ""), "", *_slide_lines(slide)]
        notes = slide.notes_slide.notes_text_frame.text.strip() if slide.has_notes_slide else ""
        if notes:
            lines += ["", "> Speaker notes: " + " ".join(notes.split())]
        sections.append("\n".join(lines).strip())
    return "\n\n".join(sections)


def _trimmed(rows: Iterable[Sequence[object]]) -> tuple[list[list[object]], bool, int]:
    """Rows cut to the limits, whether rows were left out, and the widest row seen."""
    kept: list[list[object]] = []
    more = False
    widest = 0
    for index, row in enumerate(rows):
        if index >= MAX_ROWS:
            more = True
            break
        widest = max(widest, len(row))
        kept.append(list(row[:MAX_COLUMNS]))
    while kept and all(value in (None, "") for value in kept[-1]):
        kept.pop()
    width = max(
        (max((i + 1 for i, v in enumerate(row) if v not in (None, "")), default=0) for row in kept),
        default=0,
    )
    return [row[:width] for row in kept], more, widest


def xlsx_markdown(body: bytes) -> str:
    from openpyxl import load_workbook  # noqa: PLC0415

    workbook = load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    sections = []
    try:
        for sheet in workbook.worksheets:
            rows, more, widest = _trimmed(sheet.iter_rows(values_only=True))
            # Read-only mode takes the size from the sheet's dimension record, which some
            # exporters omit; then only what was read is known.
            columns = sheet.max_column or widest
            if sheet.max_row:
                size = f"{sheet.max_row} rows x {columns} columns"
            elif more:
                size = f"more than {MAX_ROWS} rows x {columns} columns"
            else:
                size = f"{len(rows)} rows x {columns} columns"
            lines = [f"## Sheet: {sheet.title} ({size})", ""]
            lines.append(table(rows) if rows else "The sheet is empty.")
            if more or columns > MAX_COLUMNS:
                lines += [
                    "",
                    f"Showing the first {MAX_ROWS} rows and {MAX_COLUMNS} columns; the rest "
                    "of the sheet is not included.",
                ]
            sections.append("\n".join(lines))
    finally:
        workbook.close()
    return "\n\n".join(sections)


def office_markdown(raw: RawResource, kind: OfficeKind) -> str:
    check_expansion(raw.body, kind)
    if kind == "docx":
        return docx_markdown(raw.body, raw.final_url)
    if kind == "pptx":
        return pptx_markdown(raw.body)
    return xlsx_markdown(raw.body)
