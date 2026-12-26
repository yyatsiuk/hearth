"""Word 97-2003 files read through their piece table."""

# ruff: noqa: RUF001 - Cyrillic letters are the point

import struct
from datetime import UTC, datetime

from hearth.engine.direct.resources import from_raw
from hearth.models import Document
from hearth.raw_resource import RawResource
from tests.support.office_old import compound, word

IN_TABLE = struct.pack("<HB", 0x2416, 1)
ROW_END = IN_TABLE + struct.pack("<HB", 0x2417, 1)


def read(body: bytes, content_type: str = "application/msword") -> Document:
    url = "https://example.com/file"
    headers = {"content-type": content_type}
    document = from_raw(RawResource(url, url, 200, headers, body, datetime.now(UTC)))
    assert document is not None
    return document


def test_pieces_headings_tables_and_fields() -> None:
    body = word(
        [
            ("Orchard plan\rCafé apples.\r", True),
            ("Дом і сад, 東京\x0bsecond line\r", False),
            ("Fruit\x07Count\x07\x07Pear\x0712\x07\x07", True),
            ('See \x13 HYPERLINK "x" \x14the list\x15 now.\x01\r', True),
        ],
        {
            0: (1, b""),
            **dict.fromkeys((3, 4, 6, 7), (0, IN_TABLE)),
            5: (0, ROW_END),
            8: (0, ROW_END),
        },
    )
    document = read(body, "text/plain")
    assert document.status == "ok" and document.content_type == "office"
    text = document.markdown
    assert text.startswith("# Orchard plan\n\nCafé apples.\n\nДом і сад, 東京\nsecond line")
    assert "| Fruit | Count |" in text and "| Pear | 12 |" in text
    assert text.endswith("See the list now.")


def test_many_paragraphs_keep_their_order() -> None:
    body = word([("".join(f"Line {n}\r" for n in range(30)), True)], flags=0)
    assert read(body).markdown.split("\n\n") == [f"Line {n}" for n in range(30)]


def test_an_encrypted_file_says_so() -> None:
    document = read(word([("secret\r", True)], flags=0x0300))
    assert document.status == "unsupported"
    assert document.block and "password" in document.block.evidence
    locked = read(compound({"EncryptionInfo": b"x" * 100, "EncryptedPackage": b"y" * 600}))
    assert locked.block and "password" in locked.block.evidence


def test_damaged_files_are_reported() -> None:
    good = word([("words\r", True)])
    looped = bytearray(good)
    looped[-512:] = struct.pack("<128I", *([0] * 128))  # every chain returns to sector 0
    huge = bytearray(good)
    struct.pack_into("<I", huge, 512 + 154 + 33 * 8 + 4, 0xFFFFFF00)  # the piece table's length
    for body in (good[:700], bytes(looped), bytes(huge), good[:8] + bytes(600)):
        document = read(body)
        assert document.status == "unsupported" and document.markdown == ""


def test_a_piece_table_cannot_repeat_the_file_into_memory() -> None:
    body = bytearray(word([("a" * 4000 + "\r", True)] + [("b", True)] * 40))
    table = body.index(struct.pack("<3I", 0, 4001, 4002))  # the piece table's positions
    descriptors = table + 42 * 4
    for piece in range(41):  # every piece is the first one's 4,001 characters again
        struct.pack_into("<I", body, table + 4 * (piece + 1), 4001 * (piece + 1))
        body[descriptors + 8 * piece : descriptors + 8 * piece + 8] = body[
            descriptors : descriptors + 8
        ]
    document = read(bytes(body))
    assert document.block and "piece table" in document.block.evidence
