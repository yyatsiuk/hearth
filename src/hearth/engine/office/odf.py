"""OpenDocument text and presentations as Markdown, in the shape of the DOCX and PPTX readers."""

from __future__ import annotations

import io
import zipfile
from html import escape
from typing import Any
from urllib.parse import urlsplit

from hearth.engine.html import html_markdown
from hearth.engine.office.epub import xml_tree
from hearth.text.markdown_table import table

_NS = "urn:oasis:names:tc:opendocument:xmlns:"
_TEXT, _TABLE, _OFFICE = f"{{{_NS}text:1.0}}", f"{{{_NS}table:1.0}}", f"{{{_NS}office:1.0}}"
_DRAW, _PRESENTATION = f"{{{_NS}drawing:1.0}}", f"{{{_NS}presentation:1.0}}"
_LINK = "{http://www.w3.org/1999/xlink}href"
# Comments, deleted text and a generated table of contents repeat or are not the document.
_SKIPPED = {
    f"{_OFFICE}annotation",
    f"{_TEXT}tracked-changes",
    f"{_TEXT}table-of-content",
}
_PARAGRAPHS = (f"{_TEXT}p", f"{_TEXT}h")
_ROWS = (f"{_TABLE}table-row",)
_CELLS = (f"{_TABLE}table-cell", f"{_TABLE}covered-table-cell")


def _inline(element: Any) -> str:
    """A paragraph's text as HTML, with its links, spacing and footnotes."""
    out = [escape(element.text or "")]
    for child in element:
        tag = child.tag
        if tag == f"{_TEXT}s":
            count = child.get(f"{_TEXT}c", "1")
            out.append(" " * min(int(count) if count.isdecimal() else 1, 100))
        elif tag == f"{_TEXT}tab":
            out.append(" ")
        elif tag == f"{_TEXT}line-break":
            out.append("<br>")
        elif tag == f"{_TEXT}a":
            href = child.get(_LINK, "")
            inner = _inline(child)
            if urlsplit(href).scheme in {"http", "https", "mailto"}:
                inner = f'<a href="{escape(href)}">{inner}</a>'
            out.append(inner)
        elif tag == f"{_TEXT}note":
            body = child.find(f"{_TEXT}note-body")
            if body is not None:
                out.append(f" (note: {' '.join(_inline(p) for p in body)})")
        elif tag == f"{_DRAW}frame":
            out.append(" ".join(_inline(p) for p in child.iter(*_PARAGRAPHS)))
        elif isinstance(tag, str) and tag not in _SKIPPED:
            out.append(_inline(child))
        out.append(escape(child.tail or ""))
    return "".join(out)


def _rows(element: Any) -> list[list[Any]]:
    rows = []
    for row in element.iter(*_ROWS):
        cells: list[Any] = []
        for cell in row:
            if cell.tag in _CELLS:
                count = cell.get(f"{_TABLE}number-columns-repeated", "1")
                cells += [cell] * min(int(count) if count.isdecimal() else 1, 64)
        rows.append(cells)
    return rows


def _block(element: Any) -> str:
    tag = element.tag
    if not isinstance(tag, str) or tag in _SKIPPED:
        return ""
    if tag == f"{_TEXT}h":
        level = element.get(f"{_TEXT}outline-level", "1")
        depth = min(max(int(level), 1), 6) if level.isdecimal() else 1
        return f"<h{depth}>{_inline(element)}</h{depth}>"
    if tag == f"{_TEXT}p":
        style = element.get(f"{_TEXT}style-name", "")
        name = {"Title": "h1", "Subtitle": "h2"}.get(style, "p")
        return f"<{name}>{_inline(element)}</{name}>"
    if tag == f"{_TEXT}list":
        items = "".join(f"<li>{_blocks(item)}</li>" for item in element)
        return f"<ul>{items}</ul>"
    if tag == f"{_TABLE}table":
        rows = "".join(
            "<tr>" + "".join(f"<td>{_blocks(cell)}</td>" for cell in row) + "</tr>"
            for row in _rows(element)
        )
        return f"<table>{rows}</table>"
    return _blocks(element)


def _blocks(element: Any) -> str:
    return "".join(_block(child) for child in element)


def _content(body: bytes, part: str) -> Any:
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        found = xml_tree(archive.read("content.xml")).find(f"{_OFFICE}body/{_OFFICE}{part}")
    if found is None:
        raise ValueError(f"The file holds no {part} body")
    return found


def odt_markdown(body: bytes, base: str) -> str:
    return html_markdown(_blocks(_content(body, "text")), base)


def _plain(element: Any) -> str:
    """A paragraph's words alone, as a slide shows them."""
    parts = [element.text or ""]
    for child in element:
        if child.tag in {f"{_TEXT}s", f"{_TEXT}tab", f"{_TEXT}line-break"}:
            parts.append(" ")
        elif isinstance(child.tag, str) and child.tag not in _SKIPPED:
            parts.append(_plain(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _bullets(element: Any, depth: int = 0) -> list[str]:
    lines = []
    for child in element:
        if child.tag in _PARAGRAPHS:
            if text := " ".join(_plain(child).split()):
                lines.append("  " * depth + "- " + text)
        elif child.tag == f"{_TEXT}list":
            for item in child:
                lines += _bullets(item, depth + (1 if element.tag == f"{_TEXT}list-item" else 0))
        elif child.tag == f"{_TABLE}table":
            grid = [[" ".join(_plain(c).split()) for c in _cells(row)] for row in _rows(child)]
            lines += ["", table(grid), ""]
        elif isinstance(child.tag, str) and child.tag not in _SKIPPED:
            lines += _bullets(child, depth)
    return lines


def _cells(row: list[Any]) -> list[Any]:
    """Each cell's first paragraph; an empty cell reads as empty."""
    return [
        paragraph if (paragraph := cell.find(f"{_TEXT}p")) is not None else cell for cell in row
    ]


def _slide(page: Any, number: int) -> str:
    title, lines, notes = "", [], ""
    for shape in page:
        if shape.tag == f"{_PRESENTATION}notes":
            # The notes page also holds a thumbnail of the slide; its text boxes are the notes.
            said = [_plain(p) for p in shape.iter(*_PARAGRAPHS)]
            notes = " ".join(" ".join(said).split())
        elif shape.get(f"{_PRESENTATION}class") == "title" and not title:
            title = " ".join(" ".join(_plain(p) for p in shape.iter(*_PARAGRAPHS)).split())
        else:
            lines += _bullets(shape)
    head = f"## Slide {number}" + (f": {title}" if title else "")
    out = [head, "", *lines]
    if notes:
        out += ["", f"> Speaker notes: {notes}"]
    return "\n".join(out).strip()


def odp_markdown(body: bytes) -> str:
    pages = _content(body, "presentation").findall(f"{_DRAW}page")
    return "\n\n".join(_slide(page, number) for number, page in enumerate(pages, 1))
