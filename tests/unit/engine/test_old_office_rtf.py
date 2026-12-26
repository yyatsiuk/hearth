"""RTF reads as paragraphs, headings and tables; fonts and pictures stay out."""

from datetime import UTC, datetime

from hearth.engine.direct.resources import from_raw
from hearth.models import Document
from hearth.raw_resource import RawResource


def read(body: bytes, content_type: str = "application/rtf") -> Document:
    url = "https://example.com/file"
    headers = {"content-type": content_type}
    document = from_raw(RawResource(url, url, 200, headers, body, datetime.now(UTC)))
    assert document is not None
    return document


HEAD = (
    rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0\fnil Plainface;}{\f1\fnil\fcharset204 Other;}}"
    rb"{\colortbl;\red0\green0\blue0;}{\stylesheet{\s1 heading 1;}}{\info{\title hidden title}}"
)


def test_paragraphs_headings_and_tables() -> None:
    body = HEAD + (
        rb"\pard\s1\outlinelevel0 Orchard plan\par\pard Green apples.\line Red ones.\par"
        rb"\trowd\cellx100\cellx200\pard\intbl Fruit\cell Count\cell\row"
        rb"\trowd\cellx100\cellx200\pard\intbl Pear\cell 12\cell\row"
        rb"\pard After the table.\par}"
    )
    text = read(body, "text/rtf").markdown
    assert "# Orchard plan" in text
    assert "Green apples.\nRed ones." in text
    assert "| Fruit | Count |" in text and "| Pear | 12 |" in text
    assert text.endswith("After the table.")
    assert "Plainface" not in text and "hidden title" not in text


def test_code_pages_and_unicode_escapes() -> None:
    body = HEAD + (
        rb"\pard\f0 caf\'e9 \f1 \'ec\'e8\'f0\f0\par"
        rb"\uc1 \u1076?\u1086?\u1084? \u-10179?\u-8704? end\par}"
    )
    text = read(body).markdown
    assert "café мир" in text
    assert "дом \U0001f600 end" in text


def test_pictures_objects_and_binary_data_are_left_out() -> None:
    body = HEAD + (
        rb"\pard Before {\pict\pngblip 89504e47aabbcc}{\*\shppict{\pict\bin4 {}\x00}}"
        rb"{\object{\*\objdata 0105000002}{\result shown}}"
        rb"{\field{\*\fldinst HYPERLINK x}{\fldrslt link words}} after\par}"
    )
    assert read(body).markdown == "Before shownlink words after"


def test_damaged_rtf_is_reported_or_read_without_a_crash() -> None:
    for body in (rb"{\rtf1 cut off \bin999999999 x", rb"{\rtf1" + b"{" * 100_000, b"{\\rtf1}"):
        assert read(body).status in {"ok", "unsupported"}


def test_footnotes_go_to_the_end_and_leave_the_table_alone() -> None:
    body = HEAD + (
        rb"\trowd\cellx100\cellx200\pard\intbl Pear{\super\chftn{\footnote\pard\plain \chftn"
        rb" Added later.\par}}\cell 12\cell\row\pard Rest.\par}"
    )
    assert read(body).markdown == (
        "| Pear[1] | 12 |\n|---|---|\n\nRest.\n\n## Footnotes\n\n[1] Added later."
    )
