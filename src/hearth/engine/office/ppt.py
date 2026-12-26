"""A PowerPoint 97-2003 file as Markdown: each slide's title, text and speaker notes.

Text is in the slide's own boxes, or in the document's outline with the box referring to
it. A table's cells are boxes of their own and come out as lines.
"""

from __future__ import annotations

import struct
from collections.abc import Iterable
from dataclasses import dataclass, field

from hearth.engine.office.cfb import Compound
from hearth.engine.office.limits import OfficeEncrypted, OfficeRefused
from hearth.engine.office.ppt_records import Record, inside, persisted, record_at, records

_DOCUMENT, _SLIDE, _NOTES, _NOTES_ATOM = 0x03E8, 0x03EE, 0x03F0, 0x03F1
_TEXT_LIST, _SLIDE_PLACE, _OUTLINE_REFERENCE = 0x0FF0, 0x03F3, 0x0F9E
_TEXT_KIND, _WIDE_TEXT, _BYTE_TEXT = 0x0F9F, 0x0FA0, 0x0FA8
_ENCRYPTED_TOKEN = 0xF3D1C4DF
_TITLES = {0, 6}  # title and centred title
_SLIDES, _NOTE_PAGES = 0, 2  # instances of the outline lists


@dataclass(slots=True)
class _Text:
    kind: int = 4  # "other"
    value: str = ""


@dataclass(slots=True)
class _Page:
    number: int  # the saved object
    slide_id: int
    outline: list[_Text] = field(default_factory=list)


def _read_text(data: bytes, atom: Record) -> str:
    raw = data[atom.start : atom.end]
    # A byte atom holds the low bytes of characters below U+0100.
    text = raw.decode("utf-16-le", "replace") if atom.kind == _WIDE_TEXT else raw.decode("latin-1")
    return text.replace("\x0b", "\r")


def _take(data: bytes, atom: Record, found: list[_Text], kind: int) -> int:
    """Add a text atom's words; the kind of the next one."""
    if atom.kind == _TEXT_KIND and atom.end - atom.start >= 4:
        return int.from_bytes(data[atom.start : atom.start + 4], "little")
    if atom.kind in {_WIDE_TEXT, _BYTE_TEXT}:
        found.append(_Text(kind, _read_text(data, atom)))
        return 4
    return kind


def _pages(data: bytes, document: Record, instance: int) -> list[_Page]:
    pages: list[_Page] = []
    for listed in records(data, document.start, document.end):
        if listed.kind != _TEXT_LIST or listed.instance != instance:
            continue
        kind = 4
        for atom in records(data, listed.start, listed.end):
            if atom.kind == _SLIDE_PLACE and atom.end - atom.start >= 16:
                number, _, _, slide_id = struct.unpack_from("<IIiI", data, atom.start)
                pages.append(_Page(number, slide_id))
            elif pages:
                kind = _take(data, atom, pages[-1].outline, kind)
    return pages


def _boxes(data: bytes, container: Record, outline: list[_Text]) -> list[_Text]:
    """The page's text in its drawing order, then what only the outline holds."""
    found: list[_Text] = []
    used: set[int] = set()
    kind = 4
    for atom in inside(data, container):
        if atom.kind == _OUTLINE_REFERENCE and atom.end - atom.start >= 4:
            index = struct.unpack_from("<I", data, atom.start)[0]
            if index < len(outline) and index not in used:
                used.add(index)
                found.append(outline[index])
        else:
            kind = _take(data, atom, found, kind)
    return found + [text for index, text in enumerate(outline) if index not in used]


def _lines(texts: Iterable[_Text]) -> list[str]:
    lines = (" ".join(line.split()) for text in texts for line in text.value.split("\r"))
    # "*" alone is the placeholder of a slide number, date or footer field.
    return [line for line in lines if line and line != "*"]


def _once(data: bytes, pages: list[_Page], offsets: dict[int, int]) -> None:
    """Each page is its own stretch of the stream; repeats would make a small file cost hours."""
    total = 0
    for at in (offsets[page.number] for page in pages if page.number in offsets):
        total += int.from_bytes(data[at + 4 : at + 8], "little")
    if total > len(data):
        raise OfficeRefused("The PowerPoint file is damaged: its pages overlap")


def _notes(data: bytes, offsets: dict[int, int], pages: list[_Page]) -> dict[int, str]:
    """Each slide's speaker notes, by the slide's identifier."""
    found: dict[int, str] = {}
    for page in pages:
        if page.number not in offsets:
            continue
        container = record_at(data, offsets[page.number], _NOTES)
        for atom in records(data, container.start, container.end):
            if atom.kind == _NOTES_ATOM and atom.end - atom.start >= 4:
                slide_id = struct.unpack_from("<I", data, atom.start)[0]
                if words := " ".join(_lines(_boxes(data, container, page.outline))):
                    found[slide_id] = words
    return found


def _stream(body: bytes) -> tuple[bytes, int]:
    """The document stream and the place of its latest user edit."""
    file = Compound(body)
    user = file.stream("Current User")
    if len(user) < 20:
        raise OfficeRefused("The PowerPoint file is damaged or cut off")
    token, edit = struct.unpack_from("<II", user, 12)
    if token == _ENCRYPTED_TOKEN:
        raise OfficeEncrypted("The file is password-protected (encrypted)")
    return file.stream("PowerPoint Document"), edit


def ppt_markdown(body: bytes) -> str:
    data, edit = _stream(body)
    offsets, number = persisted(data, edit)
    if number not in offsets:
        raise OfficeRefused("The PowerPoint file is damaged or cut off")
    document = record_at(data, offsets[number], _DOCUMENT)
    note_pages, slides = _pages(data, document, _NOTE_PAGES), _pages(data, document, _SLIDES)
    _once(data, note_pages + slides, offsets)
    notes = _notes(data, offsets, note_pages)
    sections = []
    for index, page in enumerate(slides, 1):
        if page.number not in offsets:
            raise OfficeRefused("The PowerPoint file is damaged or cut off")
        texts = _boxes(data, record_at(data, offsets[page.number], _SLIDE), page.outline)
        title = " ".join(_lines(t for t in texts if t.kind in _TITLES))
        lines = [f"## Slide {index}" + (f": {title}" if title else "")]
        if body_lines := _lines(t for t in texts if t.kind not in _TITLES):
            lines += ["", *(f"- {line}" for line in body_lines)]
        if page.slide_id in notes:
            lines += ["", f"> Speaker notes: {notes[page.slide_id]}"]
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
