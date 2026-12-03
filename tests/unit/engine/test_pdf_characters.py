"""Character codes and overstrikes with separate semantic and painted evidence."""

from io import BytesIO

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from hearth.engine.pdf.reader import _parse_pdf
from hearth.engine.pdf.source import Rejected, opened
from tests.support.pdf_builder import remapped_text_pdf
from tests.unit.engine.test_pdf import resource


def text(body: bytes) -> str:
    with opened(body) as pdf:
        assert not isinstance(pdf, Rejected)
        return "\n".join(block.text for block in pdf.page(0).blocks)


@pytest.mark.parametrize("failure", [PdfReadError, TypeError])
def test_font_error_keeps_prior_corrections_and_reads_remaining_pages_with_pdfium(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failure: type[Exception]
) -> None:
    writer = PdfWriter()
    for label in (b"First", b"Second", b"Third"):
        body = remapped_text_pdf(label + b" 1\xb13", {177: "00B1"})
        writer.add_page(PdfReader(BytesIO(body)).pages[0])
    buffer = BytesIO()
    writer.write(buffer)
    attempts = 0
    original_write = PdfWriter.write

    def fail_second_probe(probe: PdfWriter, stream: BytesIO) -> object:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise failure("untrusted input from a font")
        return original_write(probe, stream)

    monkeypatch.setattr(PdfWriter, "write", fail_second_probe)
    doc = _parse_pdf(resource(buffer.getvalue()))
    assert doc.status == "ok" and doc.stats.pages == 3
    assert "First 1\u20133" in doc.markdown
    assert "Second 1±3" in doc.markdown
    assert "Third 1±3" in doc.markdown
    assert attempts == 2
    assert caplog.messages == [
        f"PDF font inspection disabled on page 2 ({failure.__name__}); using PDFium glyphs"
    ]


def test_one_font_can_map_a_dash_and_a_real_sign_to_the_same_unicode() -> None:
    # Helvetica's StandardEncoding has both dashes. This invented Differences array
    # also puts plusminus and Eth at two other codes in the very same text object.
    body = remapped_text_pdf(
        b"1\xb13 red\xd0blue 4X2 Y",
        {177: "00B1", 208: "00D0", 88: "00B1", 89: "00D0"},
        encoding=b"<< /BaseEncoding /StandardEncoding /Differences [88 /plusminus /Eth] >>",
    )
    assert "1\u20133 red\u2014blue 4±2 Ð" in text(body)


def test_opaque_glyph_names_cannot_overrule_the_text_map() -> None:
    body = remapped_text_pdf(
        b"1\xb13 red\xd0blue",
        {177: "00B1", 208: "00D0"},
        encoding=b"<< /BaseEncoding /StandardEncoding /Differences [177 /g9 208 /g12] >>",
    )
    assert "1±3 redÐblue" in text(body)


def test_later_painted_diacritics_compose_only_at_the_base_position() -> None:
    body = remapped_text_pdf(
        b"",
        {122: "02DA", 121: "00B4"},
        encoding=b"<< /BaseEncoding /WinAnsiEncoding /Differences [121 /acute /ring] >>",
        content=(
            b"BT /F1 12 Tf 72 720 Td (A and E) Tj 0 -22 Td (A) Tj ET "
            b"BT /F1 12 Tf 74 722 Td (z) Tj 35 0 Td (y) Tj ET "
            b"BT /F1 12 Tf 84 698 Td (z) Tj ET"
        ),
    )
    found = text(body)
    assert "Å and É" in found
    assert found.count("˚") == 1


@pytest.mark.parametrize("encoding", [None, b"<< /Differences [88 /plusminus] >>"])
def test_unembedded_core_fonts_have_an_implicit_standard_encoding(encoding: bytes | None) -> None:
    body = remapped_text_pdf(b"1\xb13", {177: "00B1"}, encoding=encoding)
    assert text(body) == "1\u20133"


def test_an_opaque_subset_cannot_certify_a_dash_from_its_base_encoding() -> None:
    body = remapped_text_pdf(b"1\xb13", {177: "00B1"}, encoding=b"/StandardEncoding")
    writer = PdfWriter()
    page = writer.add_page(PdfReader(BytesIO(body)).pages[0])
    font = page["/Resources"]["/Font"]["/F1"]
    font[NameObject("/BaseFont")] = NameObject("/ABCDEF+Unidentified")
    font[NameObject("/FontDescriptor")] = DictionaryObject(
        {NameObject("/CharSet"): TextStringObject("/g1/g2/g3")}
    )
    buffer = BytesIO()
    writer.write(buffer)
    assert text(buffer.getvalue()) == "1±3"


def test_other_font_can_use_the_same_private_values_as_a_probe() -> None:
    first = remapped_text_pdf(
        b"",
        {177: "00B1", 88: "00B1"},
        encoding=b"/StandardEncoding",
        content=b"BT /F1 12 Tf 72 720 Td (1\xb13 X) Tj /Other 12 Tf (yz) Tj ET",
    )
    other = remapped_text_pdf(b"yz", {121: "E0B1", 122: "E0D0"}, encoding=b"/UnknownEncoding")
    writer = PdfWriter()
    page = writer.add_page(PdfReader(BytesIO(first)).pages[0])
    font = PdfReader(BytesIO(other)).pages[0]["/Resources"]["/Font"]["/F1"]
    page["/Resources"]["/Font"][NameObject("/Other")] = font.clone(writer).indirect_reference
    output = BytesIO()
    writer.write(output)
    assert text(output.getvalue()) == "1\u20133 ±\ue0b1\ue0d0"


@pytest.mark.parametrize(
    ("code", "name", "accented"), [("02C7", "caron", "Č"), ("02C6", "circumflex", "Ĉ")]
)
def test_spacing_modifier_letters_can_compose(code: str, name: str, accented: str) -> None:
    body = remapped_text_pdf(
        b"",
        {122: code},
        encoding=f"<< /BaseEncoding /WinAnsiEncoding /Differences [122 /{name}] >>".encode(),
        content=b"BT /F1 12 Tf 72 720 Td (C) Tj ET BT /F1 12 Tf 74 722 Td (z) Tj ET",
    )
    assert text(body) == accented


def test_overprinted_hat_has_a_combining_form_when_no_precomposed_letter_exists() -> None:
    body = remapped_text_pdf(
        b"",
        {122: "02C6"},
        encoding=b"<< /BaseEncoding /WinAnsiEncoding /Differences [122 /circumflex] >>",
        content=b"BT /F1 12 Tf 72 720 Td (x) Tj ET BT /F1 12 Tf 73 722 Td (z) Tj ET",
    )
    assert text(body) == "x\u0302"


def test_wrong_accent_slots_compose_but_correct_letters_with_the_same_values_survive() -> None:
    body = remapped_text_pdf(
        b"",
        {180: "00C2", 168: "00C8", 194: "00C2", 200: "00C8", 112: "0131"},
        encoding=b"<< /BaseEncoding /WinAnsiEncoding /Differences [112 /dotlessi] >>",
        content=(
            b"BT /F1 12 Tf 72 720 Td (p) Tj 30 0 Td (o) Tj 30 0 Td (\xc2\xc8) Tj ET "
            b"BT /F1 12 Tf 72 720 Td (\xb4) Tj 31 0 Td (\xa8) Tj ET"
        ),
    )
    found = text(body)
    assert "í" in found and "ö" in found and "ÂÈ" in found


def test_quotes_daggers_and_stroked_letter_require_the_named_encoding_and_wrong_slot() -> None:
    body = remapped_text_pdf(
        b"\x93Q\x94 \x86 \x87 Z \xaa \xba \xb2 \xb3 \xe8",
        {
            147: "00AA",
            148: "00BA",
            134: "00B2",
            135: "00B3",
            90: "00E8",
            170: "00AA",
            186: "00BA",
            178: "00B2",
            179: "00B3",
            232: "00E8",
        },
        encoding=b"<< /BaseEncoding /WinAnsiEncoding /Differences [90 /Lslash] >>",
    )
    assert text(body) == "\u201cQ\u201d † ‡ Ł ª º ² ³ è"
