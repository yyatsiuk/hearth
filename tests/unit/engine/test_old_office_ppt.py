"""PowerPoint 97-2003 decks read slide by slide."""

# ruff: noqa: RUF001 - Cyrillic letters are the point

import struct
from datetime import UTC, datetime

from hearth.engine.direct.resources import from_raw
from hearth.models import Document
from hearth.raw_resource import RawResource
from tests.support.office_old import powerpoint


def read(body: bytes) -> Document:
    url = "https://example.com/file"
    headers = {"content-type": "application/octet-stream"}
    document = from_raw(RawResource(url, url, 200, headers, body, datetime.now(UTC)))
    assert document is not None
    return document


def test_titles_text_and_notes_slide_by_slide() -> None:
    body = powerpoint(
        [
            ([(0, "Orchard plan"), (1, "Green apples\rRed pears")], "Speak slowly"),
            ([(6, "Сад і дім"), (4, "Line\x0bbroken")], ""),
        ]
    )
    document = read(body)
    assert document.status == "ok" and document.content_type == "office"
    assert document.markdown == (
        "## Slide 1: Orchard plan\n\n- Green apples\n- Red pears\n\n> Speaker notes: Speak slowly"
        "\n\n## Slide 2: Сад і дім\n\n- Line\n- broken"
    )


def test_encrypted_and_damaged_decks_are_reported() -> None:
    locked = read(powerpoint([([(0, "x")], "")], token=0xF3D1C4DF))
    assert locked.block and "password" in locked.block.evidence
    good = powerpoint([([(0, "Title")], "")])
    for body in (good[:900], good.replace(b"\xf5\x0f", b"\x00\x00")):
        document = read(body)
        assert document.status == "unsupported" and document.markdown == ""


def test_a_slide_listed_again_and_again_is_refused() -> None:
    body = bytearray(powerpoint([([(0, "x"), (1, "T" * 4000)], "")] + [([(0, "x")], "")] * 40))
    for number in range(3, 43):  # every later entry names the first slide's object
        at = body.index(struct.pack("<IIiI", number, 0, 1, 254 + number))
        struct.pack_into("<I", body, at, 2)
    assert read(bytes(body)).status == "unsupported"
