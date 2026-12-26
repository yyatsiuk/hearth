"""An EPUB book as Markdown: its chapters in the spine's reading order."""

from __future__ import annotations

import io
import posixpath
import zipfile
from typing import Any
from urllib.parse import unquote, urlsplit

import lxml.html
from lxml import etree

from hearth.engine.html import html_markdown

# A long novel is about 1 MB of XHTML; past this a book is cut and says so.
MAX_BOOK_TEXT = 16 * 1024**2

_CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
_OPF = "{http://www.idpf.org/2007/opf}"
_DC = "{http://purl.org/dc/elements/1.1/}"


def xml_tree(body: bytes) -> Any:
    """An untrusted XML part: no entity is expanded and nothing is fetched."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=False)
    return etree.fromstring(body, parser)


def _package(archive: zipfile.ZipFile) -> tuple[Any, str]:
    container = xml_tree(archive.read("META-INF/container.xml"))
    root = container.find(f".//{_CONTAINER}rootfile")
    if root is None:
        raise ValueError("The book names no package file")
    path = root.get("full-path", "")
    return xml_tree(archive.read(path)), posixpath.dirname(path)


def _chapters(package: Any, folder: str) -> list[str]:
    """The XHTML members in reading order, without the navigation file."""
    items = {item.get("id"): item for item in package.iter(f"{_OPF}item")}
    found: list[str] = []
    for ref in package.iter(f"{_OPF}itemref"):
        item = items.get(ref.get("idref"))
        if item is None or "nav" in item.get("properties", "").split():
            continue
        if item.get("media-type") not in {"application/xhtml+xml", "text/html"}:
            continue
        member = posixpath.normpath(posixpath.join(folder, unquote(item.get("href", ""))))
        if member not in found:
            found.append(member)
    return found


def _chapter(body: bytes) -> str:
    codec = "utf-16" if body.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = body.decode(codec, errors="replace")
    if text.lstrip().startswith("<?xml"):
        text = text.lstrip().partition("?>")[2]
    if not text.strip():
        return ""
    document = lxml.html.document_fromstring(text)
    page = document.find("body")
    if page is None:
        return ""
    for link in page.iter("a"):
        # A link between the book's own parts leads nowhere outside the file.
        if urlsplit(link.get("href", "")).scheme not in {"http", "https", "mailto"}:
            link.attrib.pop("href", None)
    for picture in list(page.iter("img")):
        alt = " ".join(picture.get("alt", "").split())
        picture.tail = (f"[picture: {alt}]" if alt else "") + (picture.tail or "")
        picture.drop_tree()
    return str(lxml.html.tostring(page, encoding="unicode"))


def _lead(package: Any) -> str:
    parts = []
    for name in ("title", "creator"):
        element = package.find(f".//{_DC}{name}")
        if element is not None and element.text and element.text.strip():
            parts.append(" ".join(element.text.split()))
    return " by ".join(parts)


def epub_markdown(body: bytes, base: str) -> str:
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        package, folder = _package(archive)
        chapters = _chapters(package, folder)
        lead = _lead(package)
        sections = [f"Book: {lead}"] if lead else []
        read = 0
        for number, member in enumerate(chapters):
            read += archive.getinfo(member).file_size
            if read > MAX_BOOK_TEXT:
                sections.append(
                    f"Cut here: the book's text is over {MAX_BOOK_TEXT // 1024**2} MB; "
                    f"{len(chapters) - number} of its {len(chapters)} parts are not included."
                )
                break
            if markup := _chapter(archive.read(member)):
                sections.append(html_markdown(markup, base).strip())
    return "\n\n".join(part for part in sections if part)
