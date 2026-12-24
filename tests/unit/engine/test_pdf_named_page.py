"""A query that names a page of a scan is answered from that page before the rest is read."""

import json
import re
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from functools import cache
from types import SimpleNamespace

import pytest

from hearth.cache import ocr_pages
from hearth.cache.inputs import pdf_view
from hearth.cache.store import _other_pages
from hearth.engine.direct.client import RawResource
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.engine.pdf import reader
from hearth.engine.pdf.ocr_layout import OcrLine
from hearth.engine.pdf.source import PdfSource
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.reading.focus import focused
from hearth.reading.pdf_named import Plan, Request, printed_shift, request, spans
from tests.support.pdf_builder import PdfBuilder
from tests.support.scanned_pdf import scanned


@cache
def scan(pages: int) -> bytes:
    pdf = PdfBuilder()
    for number in range(1, pages + 1):
        pdf.page().text(56, 60, f"Sheet {number}", size=18)
    return scanned(pdf.build(), dpi=72)


def resource(body: bytes) -> RawResource:
    url = "https://example.com/manual.pdf"
    return RawResource(url, url, 200, {"content-type": "application/pdf"}, body, datetime.now(UTC))


@pytest.fixture
def engine(monkeypatch):
    """A recognition engine that reads page N as `texts[N]` and records the pages it was given."""
    seen: list[int] = []
    texts: dict[int, str] = {}
    raster = PdfSource.raster

    def rendered(self, number, dpi):
        seen.append(number + 1)
        return raster(self, number, dpi)

    def recognise(_raster, _timeout_s):
        text = texts.get(seen[-1], f"Ordinary words of sheet {seen[-1]}.")
        return tuple(
            OcrLine(line, (56, 72 + 40 * i, 400, 84 + 40 * i), 1.0)
            for i, line in enumerate(text.split("\n"))
        )

    monkeypatch.setattr(PdfSource, "raster", rendered)
    monkeypatch.setattr(pdf_ocr, "unavailable", lambda: None)
    monkeypatch.setattr(pdf_ocr, "recognise", recognise)
    return seen, texts


def read(body: bytes, query: str, *, first_page: int = 1, keep: bool = False):
    return reader._parse_pdf(
        resource(body),
        first_page,
        searching=True,
        named=request(query, first_page),
        keep=keep,
    )


@pytest.mark.parametrize(
    ("query", "pages"),
    [
        ("on page 12, what is the torque?", (12, 12)),
        ("torque p. 12", (12, 12)),
        ("see pp. 12-14 for torque", (12, 14)),
        ("pages 3 to 5", (3, 5)),
        ("what is on the 3rd page", (3, 3)),
        ("the first page of the scan", (1, 1)),
        ("page 1, the printed price", (1, 1)),
        ("pages 10 to 500", (10, 19)),
        ("a 200 page report on torque", None),
        ("page load time of 1.5 seconds", None),
        ("torque of the pump", None),
    ],
)
def test_the_page_a_query_names(query, pages) -> None:
    wanted = request(query)
    assert (wanted and (wanted.first, wanted.last)) == pages


def test_first_page_names_a_page_and_a_continuation_reads_in_order() -> None:
    wanted = request("torque", first_page=9)
    assert wanted is not None and (wanted.first, wanted.last) == (9, 9)
    assert request("torque on page 4", first_page=9) is None


def test_named_page_and_neighbours_are_recognised_alone(engine) -> None:
    seen, texts = engine
    texts[12] = "The torque of the pump is 40 Nm."
    doc = read(scan(30), "on page 12, what is the torque?")
    assert seen == [12, 13, 11]
    assert doc.meta["pdf_read_pages"] == "11-13" and doc.meta["pdf_named"] == "12"
    assert doc.markdown.index("<!-- page 11 (OCR)") < doc.markdown.index("40 Nm")
    assert doc.diagnostics.warnings[0] == "pdf_named_page"
    assert "pdf_time_limit" not in doc.diagnostics.warnings
    with focused("on page 12, what is the torque?", 30_000):
        reply = render_document(doc, query="on page 12, what is the torque?")
    assert "40 Nm" in reply and "only pages 11-13 of 30" in reply
    assert "read by its position in the file" in reply and "first_page=14" in reply


def test_a_named_page_with_text_answers_without_the_query_words(engine) -> None:
    seen, _ = engine
    read(scan(8), "page 5 gasket torque")
    assert seen == [5, 6, 4]


def test_a_blank_named_page_reads_on_in_order(engine) -> None:
    seen, texts = engine
    texts[5] = ""
    doc = read(scan(8), "page 5 gasket torque")
    assert seen == [5, 6, 4, 1, 2, 3, 7, 8]
    assert doc.meta["pdf_named_on"] == "true" and "pdf_partial" not in doc.diagnostics.warnings


def test_without_a_named_page_the_pages_are_read_in_order(engine) -> None:
    seen, _ = engine
    doc = read(scan(4), "gasket torque")
    assert seen == [1, 2, 3, 4]
    assert "pdf_named" not in doc.meta and "pdf_read_pages" not in doc.meta


def test_a_named_page_past_the_end_is_said_and_the_file_read(engine) -> None:
    seen, _ = engine
    doc = read(scan(3), "page 40 torque")
    assert sorted(seen) == [1, 2, 3]
    with focused("page 40 torque", 30_000):
        assert "the file has 3 pages" in render_document(doc, query="page 40 torque")


def test_printed_numbers_that_differ_from_positions_are_followed(engine) -> None:
    seen, texts = engine
    for position in range(1, 31):
        texts[position] = (
            f"Words of this sheet about pumps.\n{position - 8 if position > 8 else 'x'}"
        )
    doc = read(scan(30), "page 12 pumps")
    assert seen == [12, 13, 11, 20, 21, 19]
    assert doc.meta["pdf_named_at"] == "20" and doc.meta["pdf_named_by"] == "printed"
    assert doc.meta["pdf_read_pages"] == "11-13, 19-21"


def test_page_labels_put_a_printed_number_elsewhere(engine, monkeypatch) -> None:
    seen, texts = engine
    texts[20] = "pumps"
    monkeypatch.setattr(PdfSource, "labelled", lambda self, pages: (20,))
    doc = read(scan(30), "page 12 pumps")
    assert seen[:2] == [12, 20] and doc.meta["pdf_named_by"] == "label"


def test_recognised_pages_are_not_recognised_again(engine) -> None:
    seen, texts = engine
    texts[2] = "torque"
    body = scan(5)
    read(body, "page 2 torque", keep=True)
    assert seen == [2, 3, 1]
    seen.clear()
    doc = read(body, "gasket", keep=True)
    assert seen == [4, 5] and "torque" in doc.markdown
    ocr_pages.clear()
    seen.clear()
    read(body, "gasket", keep=True)
    assert seen == [1, 2, 3, 4, 5]


@pytest.fixture
def parser(monkeypatch):
    """The parser process replaced by one that notes whether it may keep recognised pages."""
    kept: list[bool] = []

    @contextmanager
    def spawn(directory, *_, **__):
        kept.append(json.loads((directory / "task.json").read_text(encoding="utf-8"))["keep"])
        url = resource(b"").url
        document = Document(
            url=url,
            final_url=url,
            status="ok",
            tier="direct",
            content_type="pdf",
            markdown="Sheet 1",
            meta={"pdf_pages": "30", "pdf_first_page": "1", "pdf_last_page": "4"},
            fetched_at=datetime.now(UTC),
        )
        (directory / "document.json").write_text(document.model_dump_json(), encoding="utf-8")
        yield SimpleNamespace(returncode=0)

    monkeypatch.setattr(reader, "spawn", spawn)
    monkeypatch.setattr(reader, "_wait_for_parser", lambda *_: None)
    return kept


@pytest.mark.parametrize(
    ("cache_control", "signed_in", "kept"),
    [("no-store", False, False), ("private", False, True), ("", True, False), ("", False, True)],
)
def test_pages_that_may_not_be_stored_are_kept_by_no_read_of_the_file(
    parser, cache_control, signed_in, kept
) -> None:
    raw = resource(b"%PDF-1.7")
    raw = replace(raw, headers={**raw.headers, "cache-control": cache_control})
    first = reader.read_pdf(raw, keep=not signed_in)
    # The next question about the file is answered from its bytes, which carry no headers.
    pdf_view(first, raw.body, ScrapeOptions(), searching=True)
    again = pdf_view(first, raw.body, ScrapeOptions(), searching=False)
    pdf_view(again, raw.body, ScrapeOptions(), searching=True)
    assert parser == [kept] * 4


def test_a_reading_of_named_pages_does_not_answer_other_queries(engine) -> None:
    _, texts = engine
    texts[12] = "torque"
    doc = read(scan(30), "page 12 torque")
    for query, other in (
        ("page 12 torque", False),
        ("page 13 pressure", False),
        ("page 25 torque", True),
        ("torque", True),
    ):
        with focused(query, 1000):
            assert _other_pages(doc, ScrapeOptions()) is other, query


def test_text_pdf_ignores_a_named_page() -> None:
    pdf = PdfBuilder()
    for number in range(1, 5):
        pdf.page().text(56, 60, f"Sheet {number} of the manual has plenty of ordinary text on it.")
    doc = reader._parse_pdf(resource(pdf.build()), searching=True, named=Request(3, 3))
    assert "pdf_named" not in doc.meta and doc.markdown.count("<!-- page") == 4


def test_printed_shift_needs_two_pages_that_agree() -> None:
    assert printed_shift({9: "a\n1", 10: "b\n2"}) == 8
    assert printed_shift({9: "a\n1", 10: "b"}) == 0
    assert printed_shift({1: "1", 2: "2"}) == 0
    assert spans([1, 2, 3, 20]) == "1-3, 20"
    assert Plan(Request(1, 1), 3, 1).start() == [1, 2]


@pytest.mark.parametrize("blank", [False, True], ids=["named-and-neighbours", "reads-on"])
def test_the_reply_shows_no_line_of_a_named_page_read_twice(engine, blank) -> None:
    # The page's opening stands beside the passages (output/document/opening.py).
    _, texts = engine
    for sheet in range(1, 14):
        texts[sheet] = "\n".join(
            f"Entry {sheet}-{n} lists the torque of the pump and the gasket fitted beside it."
            for n in range(60)
        )
    if blank:
        texts[12] = ""
    query = "on page 12, what is the torque of entry 11-3?"
    doc = read(scan(13), query)
    assert len(doc.markdown) > 12_000 and doc.meta["pdf_named"] == "12"
    with focused(query, 30_000):
        reply = render_document(doc, query=query)
    assert "Start of the page:" in reply and "Passages for" in reply
    entries = re.findall(r"Entry \d+-\d+ lists", reply)
    assert entries and len(entries) == len(set(entries))
