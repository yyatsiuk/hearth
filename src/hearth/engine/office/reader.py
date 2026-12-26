"""Word, PowerPoint and Excel files as Markdown: reports, decks and spreadsheets agents can read.

Word keeps headings, lists, links and tables through hearth's HTML-to-Markdown emitter;
each slide becomes a section with its tables and speaker notes; each sheet becomes a table.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator, Sequence
from typing import Any

from lxml import etree

from hearth.engine.html import html_markdown
from hearth.engine.office import limits
from hearth.engine.office.formulas import Formulas, marks_in, shown_note
from hearth.engine.office.kinds import OLE, package_kind
from hearth.engine.office.limits import OfficeKind as OfficeKind  # noqa: PLC0414
from hearth.engine.office.limits import OfficeRefused as OfficeRefused  # noqa: PLC0414
from hearth.engine.office.limits import OfficeTooLarge as OfficeTooLarge  # noqa: PLC0414
from hearth.engine.office.limits import check_expansion, not_shown, trimmed
from hearth.raw_resource import RawResource

# Earlier clients can still import the public table helpers from this module.
from hearth.text.markdown_table import cell as cell  # noqa: PLC0414
from hearth.text.markdown_table import table as table  # noqa: PLC0414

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


def office_kind(raw: RawResource) -> OfficeKind | None:
    content_type = raw.headers.get("content-type", "").lower().split(";")[0].strip()
    # The bytes win over a media type: servers call old Excel files by the new type.
    if package := package_kind(raw.body):
        return package
    if raw.body.startswith(OLE):
        return None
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


def docx_markdown(body: bytes, base: str) -> str:
    import mammoth  # noqa: PLC0415 - large optional parsers load only for these files

    # Word's Title and Subtitle styles are the document's headings in practice.
    styles = "p[style-name='Title'] => h1:fresh\np[style-name='Subtitle'] => h2:fresh"
    # Picture bytes are never shown; inlined as base64 a 39 MB report took 352 MB to read.
    unread = mammoth.images.img_element(lambda _: {"src": ""})
    html = mammoth.convert_to_html(io.BytesIO(body), style_map=styles, convert_image=unread).value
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


def _sheet_marks(sheet: Any) -> dict[int, dict[int, str]]:
    """The first rows' formula cells with no stored result, by row and column (1 is the first)."""
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    formulas, found, number = Formulas(), {}, 0
    with sheet._get_source() as source:
        rows = etree.iterparse(
            source, events=("end",), tag=f"{{{ns}}}row", resolve_entities=False, no_network=True
        )
        for _, row in rows:
            try:
                number = int(row.get("r") or number + 1)
            except ValueError:
                number += 1
            if number > limits.MAX_ROWS + 1:  # one past the limit shows whether rows were left out
                break
            if marks := formulas.unsaved(row):
                found[number] = marks
            row.clear()
    return found


def _marked_rows(sheet: Any) -> Iterator[tuple[object, ...]]:
    """The sheet's rows as openpyxl reads them, a formula without a stored result marked."""
    marks = _sheet_marks(sheet)
    for number, row in enumerate(sheet.iter_rows(values_only=True), 1):
        if number not in marks:
            yield row
            continue
        cells = list(row)
        cells += [None] * (max(marks[number]) - len(cells))
        for column, mark in marks[number].items():
            cells[column - 1] = mark
        yield tuple(cells)


def xlsx_markdown(body: bytes) -> str:
    from openpyxl import load_workbook  # noqa: PLC0415

    workbook = load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    sections = []
    try:
        for sheet in workbook.worksheets:
            rows, more, widest = trimmed(_marked_rows(sheet))
            # Read-only mode takes the size from the sheet's dimension record, which some
            # exporters omit; then only what was read is known.
            columns = sheet.max_column or widest
            if sheet.max_row:
                size = f"{sheet.max_row} rows x {columns} columns"
            elif more:
                size = f"more than {limits.MAX_ROWS} rows x {columns} columns"
            else:
                size = f"{len(rows)} rows x {columns} columns"
            lines = [f"## Sheet: {sheet.title} ({size})", ""]
            lines.append(table(rows) if rows else "The sheet is empty.")
            if more or columns > limits.MAX_COLUMNS:
                lines += [
                    "",
                    f"Showing the first {limits.MAX_ROWS} rows and {limits.MAX_COLUMNS} columns; "
                    "the rest of the sheet is not included.",
                ]
            lines += _left_blank(sheet, rows, columns, more)
            if note := shown_note(marks_in(rows)):
                lines += ["", note]
            sections.append("\n".join(lines))
    finally:
        workbook.close()
    return "\n\n".join(sections)


def _left_blank(
    sheet: Any, rows: Sequence[Sequence[object]], columns: int, more: bool
) -> list[str]:
    """Why the table has fewer rows or columns than the heading counts: they are blank."""
    out = []
    if not more and sheet.max_row and (blank := sheet.max_row - len(rows)) > 0:
        out.append(not_shown(blank, "trailing blank row"))
    shown = len(rows[0]) if rows else 0
    if rows and columns <= limits.MAX_COLUMNS and (blank := columns - shown) > 0:
        out.append(not_shown(blank, "trailing blank column"))
    return ["", " ".join(out)] if out else []


def _open_markdown(raw: RawResource, kind: OfficeKind) -> str:
    """A book, or an OpenDocument text or presentation."""
    from hearth.engine.office.epub import epub_markdown  # noqa: PLC0415 - loads for these only
    from hearth.engine.office.odf import odp_markdown, odt_markdown  # noqa: PLC0415

    if kind == "odp":
        return odp_markdown(raw.body)
    return (epub_markdown if kind == "epub" else odt_markdown)(raw.body, raw.final_url)


def _old_markdown(body: bytes, kind: OfficeKind) -> str:
    """Word 97-2003, PowerPoint 97-2003 and RTF."""
    from hearth.engine.office.doc import doc_markdown  # noqa: PLC0415 - loads for these only
    from hearth.engine.office.ppt import ppt_markdown  # noqa: PLC0415
    from hearth.engine.office.rtf import rtf_markdown  # noqa: PLC0415

    if kind == "rtf":
        return rtf_markdown(body)
    return (doc_markdown if kind == "doc" else ppt_markdown)(body)


def office_markdown(raw: RawResource, kind: OfficeKind) -> str:
    if kind == "encrypted":
        raise limits.OfficeEncrypted("The file is password-protected (encrypted)")
    if kind in {"doc", "ppt", "rtf"}:
        return _old_markdown(raw.body, kind)
    if kind != "xls":
        check_expansion(raw.body, kind)
    if kind in {"xls", "ods"}:
        from hearth.engine.office.sheets import book_markdown  # noqa: PLC0415

        return book_markdown(raw.body)
    if kind in {"epub", "odt", "odp"}:
        return _open_markdown(raw, kind)
    if kind == "docx":
        return docx_markdown(raw.body, raw.final_url)
    if kind == "pptx":
        return pptx_markdown(raw.body)
    return xlsx_markdown(raw.body)
