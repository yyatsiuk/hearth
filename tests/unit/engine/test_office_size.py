"""Office files with pictures are bigger than the text limit; data files are not."""

import io
import zipfile

import httpx
import pytest

from hearth.engine.direct.client import TEXT_CAP, BodyTooLarge, DirectClient, size_cap
from hearth.engine.office import reader
from tests.support.engine_defaults import SchemeGate

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MB = 1024**2


@pytest.mark.parametrize(
    ("content_type", "url"),
    [
        (DOCX, "https://example.com/get?id=1"),
        ("application/msword", "https://example.com/a"),
        ("application/rtf", "https://example.com/a"),
        ("text/rtf", "https://example.com/a"),
        ("application/octet-stream", "https://example.com/files/Report.PPTX"),
        ("application/octet-stream", "https://example.com/files/report.doc?v=2"),
        ("", "https://example.com/files/book.epub"),
    ],
)
def test_office_files_get_the_larger_limit(content_type: str, url: str) -> None:
    assert size_cap(content_type, url) == 64 * MB


@pytest.mark.parametrize(
    ("content_type", "url", "disposition"),
    [
        ("application/octet-stream", "https://example.com/a", ""),
        ("application/vnd.ms-excel", "https://example.com/rows.csv", ""),
        ("application/vnd.ms-excel", "https://example.com/a", 'attachment; filename="r.csv"'),
        ("application/octet-stream", "https://example.com/rows.xlsx", ""),
        ("text/html", "https://example.com/page.doc", ""),
    ],
)
def test_other_bodies_keep_the_text_limit(content_type: str, url: str, disposition: str) -> None:
    assert size_cap(content_type, url, disposition) == TEXT_CAP


def test_word_pictures_are_not_turned_into_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """A report's pictures are tens of megabytes; inlined as base64 they tripled the memory."""
    seen: list[str] = []
    monkeypatch.setattr(reader, "html_markdown", lambda html, base: seen.append(html) or "")
    reader.docx_markdown(_docx_with_a_picture(), "https://example.com/a.docx")
    assert "<img" in seen[0] and "base64" not in seen[0]


def _docx_with_a_picture() -> bytes:
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    drawing = (
        "<w:p><w:r><w:drawing>"
        '<wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/'
        'wordprocessingDrawing">'
        '<wp:docPr id="1" name="p" descr="A chart"/>'
        '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        '<a:graphicData uri="x">'
        '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        '<pic:blipFill><a:blip r:embed="rId1"/></pic:blipFill></pic:pic>'
        "</a:graphicData></a:graphic>"
        "</wp:inline></w:drawing></w:r></w:p>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            f'xmlns:r="{rel}"><w:body>{drawing}</w:body></w:document>',
        )
        archive.writestr(
            "word/_rels/document.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{rel}/image" Target="p.png"/></Relationships>',
        )
        archive.writestr("word/p.png", b"\x89PNG\r\n\x1a\n" + bytes(64))
        archive.writestr(
            "[Content_Types].xml",
            "<Types xmlns='http://schemas.openxmlformats.org/package/2006/content-types'/>",
        )
    return out.getvalue()


async def test_the_plain_route_reads_a_large_file_by_its_address() -> None:
    body = bytes(TEXT_CAP + 1)

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "application/octet-stream"}, content=body
        )

    async with DirectClient(SchemeGate(), transport=httpx.MockTransport(respond)) as client:
        assert len((await client.fetch("https://example.com/deck.pptx", timeout=5)).body) == len(
            body
        )
        with pytest.raises(BodyTooLarge):
            await client.fetch("https://example.com/deck.bin", timeout=5)
