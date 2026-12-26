import io
import zipfile
from pathlib import Path

import pytest

from hearth.engine.direct.resources import from_raw
from hearth.reading.focus import Export
from tests.support.documents import package, raw, read

_NS = (
    " ".join(
        f'xmlns:{name}="urn:oasis:names:tc:opendocument:xmlns:{value}:1.0"'
        for name, value in [
            ("office", "office"),
            ("text", "text"),
            ("table", "table"),
            ("draw", "drawing"),
            ("presentation", "presentation"),
        ]
    )
    + ' xmlns:xlink="http://www.w3.org/1999/xlink"'
)


def _odf(kind: str, body: str, part: str, doctype: str = "") -> bytes:
    content = (
        f"{doctype}<office:document-content {_NS}><office:body><office:{part}>{body}"
        f"</office:{part}></office:body></office:document-content>"
    )
    return package(f"application/vnd.oasis.opendocument.{kind}", {"content.xml": content})


def _cell(value: str, kind: str = "string") -> str:
    attribute = f' office:value="{value}"' if kind == "float" else ""
    return (
        f'<table:table-cell office:value-type="{kind}"{attribute}>'
        f"<text:p>{value}</text:p></table:table-cell>"
    )


def _sheet(name: str, *rows: str) -> str:
    return f'<table:table table:name="{name}">{"".join(rows)}</table:table>'


def _row(*cells: str, repeat: int = 1) -> str:
    return (
        f'<table:table-row table:number-rows-repeated="{repeat}">{"".join(cells)}</table:table-row>'
    )


_PADDING = _row('<table:table-cell table:number-columns-repeated="16384"/>', repeat=1048000)
_ODS = _odf(
    "spreadsheet",
    _sheet(
        "Stock",
        _row(_cell("Fruit"), _cell("Count")),
        _row(_cell("Apple"), _cell("3", "float")),
        _row(_cell("Pear"), _cell("7", "float")),
        _PADDING,
    )
    + _sheet("Notes", _row(_cell("Plum arrives later"))),
    "spreadsheet",
)


def test_open_document_spreadsheets_read_as_sheet_tables() -> None:
    doc = from_raw(raw(_ODS))
    assert doc is not None and doc.status == "ok" and doc.content_type == "office"
    assert "## Sheet: Stock (3 rows x 2 columns)" in doc.markdown
    assert "| Fruit | Count |\n|---|---|\n| Apple | 3 |\n| Pear | 7 |" in doc.markdown
    assert "## Sheet: Notes (1 rows x 1 columns)" in doc.markdown


@pytest.mark.parametrize("name", ["stock.ods", "download"])
async def test_a_query_selects_rows_of_an_open_document_spreadsheet(name: str) -> None:
    doc = await read(_ODS, f"https://raw.githubusercontent.com/a/b/{name}", query="Pear Count")
    assert doc.ok and doc.meta["table_lookup"] == "true", doc.block
    assert "Pear" in doc.markdown and "| Apple" not in doc.markdown


async def test_a_save_writes_the_rows_of_an_open_document_spreadsheet(tmp_path) -> None:
    export = Export("", str(tmp_path / "out.csv"))
    doc = await read(_ODS, "https://raw.githubusercontent.com/a/b/s.ods", export=export)
    assert doc.ok and doc.meta.get("table_export"), (doc.block, doc.meta, doc.markdown)
    written = Path(doc.meta["table_export"]).read_text(encoding="utf-8")  # noqa: ASYNC240 - a test
    assert "Apple" in written and "Plum arrives later" in written


def test_an_open_document_without_a_mimetype_member_is_known_by_its_manifest() -> None:
    source = zipfile.ZipFile(io.BytesIO(_ODS))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("content.xml", source.read("content.xml"))
        archive.writestr(
            "META-INF/manifest.xml",
            '<manifest:manifest><manifest:file-entry manifest:full-path="/" manifest:media-type='
            '"application/vnd.oasis.opendocument.spreadsheet"/></manifest:manifest>',
        )
    doc = from_raw(raw(buffer.getvalue()))
    assert doc is not None and doc.status == "ok", doc.block
    assert "| Apple | 3 |" in doc.markdown


def test_open_document_text_keeps_headings_lists_links_and_tables() -> None:
    body = (
        '<text:h text:outline-level="1">Orchard</text:h>'
        '<text:p>Trees<text:s text:c="2"/>grow'
        "<office:annotation><text:p>hidden remark</text:p></office:annotation> "
        '<text:a xlink:href="https://example.org/a">here</text:a>.</text:p>'
        "<text:list><text:list-item><text:p>apple</text:p></text:list-item></text:list>"
        + _sheet("T", _row(_cell("Kind"), _cell("Age")), _row(_cell("Fig"), _cell("2")))
    )
    doc = from_raw(raw(_odf("text", body, "text")))
    assert doc is not None and doc.status == "ok", doc.block
    assert doc.markdown.startswith("# Orchard")
    assert "[here](https://example.org/a)" in doc.markdown and "- apple" in doc.markdown
    assert "| Fig | 2 |" in doc.markdown and "hidden remark" not in doc.markdown


def test_open_document_presentations_read_slide_by_slide() -> None:
    def frame(text: str, role: str) -> str:
        return (
            f'<draw:frame presentation:class="{role}"><draw:text-box>{text}</draw:text-box>'
            "</draw:frame>"
        )

    slide = (
        "<draw:page>"
        + frame("<text:p>Harvest plan</text:p>", "title")
        + frame(
            "<text:list><text:list-item><text:p>Pick pears</text:p>"
            "<text:list><text:list-item><text:p>early</text:p></text:list-item></text:list>"
            "</text:list-item></text:list>",
            "outline",
        )
        + "<presentation:notes>"
        + frame("<text:p>Mention rain.</text:p>", "notes")
        + "</presentation:notes></draw:page>"
    )
    doc = from_raw(raw(_odf("presentation", slide + "<draw:page/>", "presentation")))
    assert doc is not None and doc.status == "ok", doc.block
    assert doc.markdown.startswith("## Slide 1: Harvest plan")
    assert "- Pick pears\n  - early" in doc.markdown and "## Slide 2" in doc.markdown
    assert "> Speaker notes: Mention rain." in doc.markdown


def _book(chapter_one: str = "<h1>One</h1><p>Seeds&#160;sprout. <a href='two.xhtml'>next</a></p>"):
    def page(body: str) -> str:
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            f'<html xmlns="http://www.w3.org/1999/xhtml"><body>{body}</body></html>'
        )

    def item(name: str, extra: str = "") -> str:
        return f'<item id="{name}" href="{name}.xhtml" media-type="application/xhtml+xml"{extra}/>'

    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf"><metadata '
        'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Orchard Book</dc:title>'
        "<dc:creator>A. Grower</dc:creator></metadata><manifest>"
        + item("two")
        + item("nav", ' properties="nav"')
        + item("one")
        + '</manifest><spine><itemref idref="nav"/><itemref idref="one"/>'
        '<itemref idref="two"/></spine></package>'
    )
    container = (
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        '<rootfile full-path="OEBPS/book.opf"/></rootfiles></container>'
    )
    return package(
        "application/epub+zip",
        {
            "META-INF/container.xml": container,
            "OEBPS/book.opf": opf,
            "OEBPS/nav.xhtml": page("<nav><ol><li>Contents entry</li></ol></nav>"),
            "OEBPS/two.xhtml": page(
                "<h2>Two</h2><table><tr><th>Kind</th></tr><tr><td>Fig</td></tr></table>"
            ),
            "OEBPS/one.xhtml": page(chapter_one),
        },
    )


@pytest.mark.parametrize("content_type", ["application/epub+zip", "application/octet-stream"])
def test_books_read_in_spine_order_without_the_navigation_file(content_type: str) -> None:
    doc = from_raw(raw(_book(), content_type))
    assert doc is not None and doc.status == "ok", doc.block
    text = doc.markdown
    assert text.startswith("Book: Orchard Book by A. Grower")
    assert text.index("# One") < text.index("## Two") and "Contents entry" not in text
    assert "Seeds sprout. next" in text and "two.xhtml" not in text
    assert "| Fig |" in text


async def test_a_long_book_is_outlined_and_searched_like_a_page() -> None:
    chapter = "<h1>One</h1>" + "<p>Plain filler words about soil.</p>" * 400 + "<h2>Ripe</h2>"
    doc = await read(
        _book(chapter + "<p>The quince ripens in October.</p>"),
        "https://raw.githubusercontent.com/a/b/c.epub",
        query="quince ripens",
    )
    assert doc.ok and "## Ripe" in doc.markdown and "quince" in doc.markdown


@pytest.mark.parametrize("kind", ["epub", "odt", "ods", "odp"])
def test_a_package_that_inflates_past_the_cap_is_refused(kind: str) -> None:
    names = {"epub": "application/epub+zip"}
    mime = (
        names.get(kind)
        or "application/vnd.oasis.opendocument."
        + {
            "odt": "text",
            "ods": "spreadsheet",
            "odp": "presentation",
        }[kind]
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", mime, zipfile.ZIP_STORED)
        archive.writestr("content.xml", b" " * (65 * 1024**2))
    doc = from_raw(raw(buffer.getvalue()))
    assert doc is not None and doc.status == "unsupported"
    assert doc.block is not None and "so it was not read" in doc.block.evidence


def test_document_entities_are_not_expanded() -> None:
    doctype = '<!DOCTYPE x [<!ENTITY a "expanded-secret">]>'
    doc = from_raw(raw(_odf("text", "<text:p>Fig &a; tree</text:p>", "text", doctype)))
    assert doc is not None and "expanded-secret" not in doc.markdown
