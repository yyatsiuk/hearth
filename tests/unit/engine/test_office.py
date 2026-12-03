import io
import random
import re
import zipfile
from datetime import UTC, datetime

import pytest
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches

from hearth.engine.direct.client import RawResource
from hearth.engine.direct.resources import from_raw
from hearth.engine.office.reader import OfficeTooLarge, check_expansion


def _raw(body: bytes, content_type: str = "application/octet-stream") -> RawResource:
    return RawResource(
        url="https://files.example/doc",
        final_url="https://files.example/doc",
        status=200,
        headers={"content-type": content_type},
        body=body,
        fetched_at=datetime.now(UTC),
    )


def _deck() -> bytes:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Quarterly plan"
    frame = slide.placeholders[1].text_frame
    frame.text = "Hire two engineers"
    nested = frame.add_paragraph()
    nested.text, nested.level = "Backend first", 1
    grid = slide.shapes.add_table(2, 2, Inches(1), Inches(4), Inches(4), Inches(1)).table
    for (row, column), value in {
        (0, 0): "Team",
        (0, 1): "Size",
        (1, 0): "Core",
        (1, 1): "5",
    }.items():
        grid.cell(row, column).text = value
    slide.notes_slide.notes_text_frame.text = "Mention the budget."
    buffer = io.BytesIO()
    deck.save(buffer)
    return buffer.getvalue()


def test_decks_read_as_slide_sections_with_tables_and_notes() -> None:
    # Detected from the file's own parts, without an Office content type.
    doc = from_raw(_raw(_deck()))
    assert doc is not None and doc.status == "ok" and doc.content_type == "office"
    assert doc.markdown.startswith("## Slide 1: Quarterly plan")
    assert "- Hire two engineers\n  - Backend first" in doc.markdown
    assert "| Team | Size |\n|---|---|\n| Core | 5 |" in doc.markdown
    assert "> Speaker notes: Mention the budget." in doc.markdown


def test_sheets_read_as_bounded_tables(monkeypatch) -> None:
    monkeypatch.setattr("hearth.engine.office.reader.MAX_ROWS", 3)
    book = Workbook()
    sheet = book.active
    sheet.title = "Sales"
    rows = [["Month", "Revenue", None], [datetime(2026, 1, 1), 10, None], ["Feb", 12, None]]
    for row in [*rows, ["Mar", 14, None], ["Apr", 16, None]]:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    doc = from_raw(_raw(buffer.getvalue(), content_type))
    assert doc is not None and doc.status == "ok"
    # Dates lose their midnight time, and empty trailing columns are dropped.
    assert "| Month | Revenue |\n|---|---|\n| 2026-01-01 | 10 |\n| Feb | 12 |" in doc.markdown
    assert "Mar" not in doc.markdown and "Showing the first 3 rows" in doc.markdown


def test_damaged_office_files_are_saved_and_reported() -> None:
    content_type = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    doc = from_raw(_raw(b"PK\x03\x04 not really a deck", content_type))
    assert doc is not None and doc.status == "unsupported"
    assert doc.block is not None and doc.block.kind == "unreadable_office" and doc.saved_path


def _without_dimension(workbook: bytes) -> bytes:
    """Rewrite a workbook without the sheet's <dimension> record, as some exporters do."""
    source = zipfile.ZipFile(io.BytesIO(workbook))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet"):
                data = re.sub(rb"<dimension[^>]*/>", b"", data)
            target.writestr(item, data)
    return buffer.getvalue()


def test_sheets_without_a_dimension_record_still_read() -> None:
    # openpyxl's read-only mode reports max_row and max_column as None for such files.
    book = Workbook()
    sheet = book.active
    sheet.title = "Plan"
    for row in [["Month", "Revenue"], ["Jan", 10], ["Feb", 12]]:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    doc = from_raw(_raw(_without_dimension(buffer.getvalue()), content_type))
    assert doc is not None and doc.status == "ok", doc
    assert "## Sheet: Plan (3 rows x 2 columns)" in doc.markdown
    assert "| Month | Revenue |\n|---|---|\n| Jan | 10 |\n| Feb | 12 |" in doc.markdown


def test_wide_sheets_say_what_was_left_out(monkeypatch) -> None:
    monkeypatch.setattr("hearth.engine.office.reader.MAX_COLUMNS", 2)
    book = Workbook()
    book.active.append(["a", "b", "c", "d"])
    buffer = io.BytesIO()
    book.save(buffer)
    content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    for body in (buffer.getvalue(), _without_dimension(buffer.getvalue())):
        doc = from_raw(_raw(body, content_type))
        assert doc is not None and doc.status == "ok", doc
        assert "| a | b |" in doc.markdown and "| c |" not in doc.markdown
        assert "Showing the first 200 rows and 2 columns" in doc.markdown
        # Saving the Markdown would not recover the rest; the note must not promise that.
        assert "save_to" not in doc.markdown


DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _docx_with(members: dict[str, bytes]) -> bytes:
    """A minimal Word file with a one-line body, plus extra members."""
    word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    parts = {
        "[Content_Types].xml": (
            b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
            b'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            b'<Override PartName="/word/document.xml" ContentType="application/vnd.'
            b'openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
        ),
        "_rels/.rels": (
            b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            b'<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            b'relationships/officeDocument" Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": (
            f'<w:document xmlns:w="{word}"><w:body><w:p><w:r><w:t>Hello body</w:t></w:r></w:p>'
            "</w:body></w:document>"
        ).encode(),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in {**parts, **members}.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_office_file_that_inflates_past_the_cap_is_refused_with_the_reason() -> None:
    bomb = _docx_with({"word/media/pad.bin": bytes(40 * 1024 * 1024)})
    assert len(bomb) < 100_000  # a small file on the wire
    doc = from_raw(_raw(bomb, DOCX))
    assert doc is not None and doc.status == "unsupported" and not doc.markdown
    assert doc.block is not None and doc.block.kind == "unreadable_office"
    assert "pad.bin expands 1028 times" in doc.block.evidence


def test_xml_part_that_inflates_past_its_cap_is_refused() -> None:
    word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = b"<w:p><w:r><w:t>x</w:t></w:r></w:p>" * 150_000  # 5 MB of XML in about 15 KB
    document = f'<w:document xmlns:w="{word}"><w:body>'.encode() + body + b"</w:body></w:document>"
    bomb = _docx_with({"word/document.xml": document})
    assert len(bomb) < 50_000
    doc = from_raw(_raw(bomb, DOCX))
    assert doc is not None and doc.status == "unsupported"
    assert doc.block is not None and "word/document.xml expands 340 times" in doc.block.evidence


def test_office_file_with_too_many_members_is_refused() -> None:
    crowded = _docx_with({f"word/pad/{n}.txt": b"x" for n in range(5000)})
    doc = from_raw(_raw(crowded, DOCX))
    assert doc is not None and doc.status == "unsupported"
    assert doc.block is not None and "members" in doc.block.evidence


def test_ordinary_office_files_are_under_the_caps() -> None:
    doc = from_raw(_raw(_docx_with({"word/media/pad.bin": bytes(1024 * 1024)}), DOCX))
    assert doc is not None and doc.status == "ok"
    deck = from_raw(_raw(_deck()))
    assert deck is not None and deck.status == "ok"


def _varied_xml(megabytes: float) -> bytes:
    """A Word body of varied sentences: it compresses about 3:1, as a real long document does."""
    rng = random.Random(7)
    letters = "abcdefghijklmnopqrstuvwxyz"
    words = ["".join(rng.choices(letters, k=rng.randint(3, 9))) for _ in range(5000)]
    word = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    out = [f'<w:document xmlns:w="{word}"><w:body>'.encode()]
    size = 0
    while size < megabytes * 1024**2:
        text = " ".join(rng.choices(words, k=40))
        paragraph = f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>".encode()
        out.append(paragraph)
        size += len(paragraph)
    out.append(b"</w:body></w:document>")
    return b"".join(out)


def test_a_long_real_document_still_loads() -> None:
    document = _varied_xml(1.3)
    body = _docx_with({"word/document.xml": document})
    assert len(document) > 1024**2 and len(body) < len(document) // 2  # compresses like prose
    doc = from_raw(_raw(body, DOCX))
    assert doc is not None and doc.status == "ok" and doc.markdown.count("\n") > 100


def test_a_very_long_document_passes_the_size_check_without_a_parse() -> None:
    big = _docx_with({"word/document.xml": _varied_xml(12)})  # 12 MB of XML, ratio about 3
    check_expansion(big, "docx")


def test_shared_strings_bomb_is_refused() -> None:
    """The measured spreadsheet bomb: 10 MB of shared strings in about 26 KB."""
    strings = b"<sst>" + b"<si><t>aaaaaaaaaaaaaaaa</t></si>" * 330_000 + b"</sst>"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
        archive.writestr("xl/sharedStrings.xml", strings)
    assert len(strings) > 10_000_000 and len(buffer.getvalue()) < 60_000
    doc = from_raw(
        _raw(
            buffer.getvalue(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    )
    assert doc is not None and doc.status == "unsupported"
    assert doc.block is not None and "xl/sharedStrings.xml expands" in doc.block.evidence


def test_a_stored_part_past_the_absolute_cap_is_refused() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("word/document.xml", bytes(65 * 1024**2))
    with pytest.raises(OfficeTooLarge, match="per member"):
        check_expansion(buffer.getvalue(), "docx")
