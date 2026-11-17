"""PDFs that used to come back with nothing: astral characters, long files, parser crashes."""

from datetime import UTC, datetime

from hearth.engine.direct import RawResource
from hearth.engine.pdf import read_pdf
from tests.support.pdf_builder import remapped_text_pdf


def resource(body: bytes) -> RawResource:
    return RawResource(
        "https://example.com/paper.pdf",
        "https://example.com/paper.pdf",
        200,
        {"content-type": "application/pdf"},
        body,
        datetime.now(UTC),
    )


def test_character_beyond_the_basic_plane_is_one_character() -> None:
    # Math fonts map glyphs such as bold eta (U+1D6C8) to a surrogate pair, which PDFium
    # reports as two characters. Left apart they could not be encoded, and the parser died
    # without a result on 34 of 42 papers that failed on 2026-11-17 (pdf-cases parser_failed).
    pdf = remapped_text_pdf(b"where A is the gain", {0x41: "D835DEC8"})
    doc = read_pdf(resource(pdf))
    assert doc.status == "ok", doc.error
    assert "where \U0001d6c8 is the gain" in doc.markdown


def test_lone_surrogate_becomes_the_replacement_character() -> None:
    pdf = remapped_text_pdf(b"value B here", {0x42: "D800"})
    doc = read_pdf(resource(pdf))
    assert doc.status == "ok", doc.error
    assert "value \ufffd here" in doc.markdown
