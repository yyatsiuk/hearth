"""A page of a file that the query names, and a short page with what stands beside it, are whole."""

import re

import pytest

from hearth.engine.document.outside_text import META
from hearth.models import Document
from hearth.output.document import render_document
from hearth.output.document.named_page import NONE, _less_named, beside, named_page
from hearth.output.document.outside import LABEL
from tests.support.fake_engine import page

URL = "https://example.org/report.pdf"
NAMED = "counted by position in the file, whole:"
FACT = "Kestrel stood at forty-one."


def sheet(number: int, extra: str = "") -> str:
    rows = "\n\n".join(
        f"Survey remark {number}.{n} about harbour depth and tide gauges." for n in range(25)
    )
    return f"<!-- page {number} -->\n\n{rows}{extra}"


def report(**update: object) -> Document:
    text = "\n\n".join(sheet(n, f"\n\n{FACT}" if n == 9 else "") for n in range(1, 21))
    return page(URL, text=text).model_copy(update={"content_type": "pdf", **update})


def test_the_page_a_query_names_is_shown_whole_once() -> None:
    reply = render_document(report(), query="On page 9, what was the harbour depth remark?")
    assert f"Page 9, named in the query and {NAMED}" in reply
    assert sheet(9, f"\n\n{FACT}") in reply
    assert reply.count("Survey remark 9.3 ") == 1
    assert "Survey remark 14.20 " not in reply


def test_an_adapter_reading_of_a_pdf_has_its_named_page_too() -> None:
    reply = render_document(report(content_type="adapter"), query="harbour depth on page 9")
    assert FACT in reply


def test_a_first_page_longer_than_the_opening_is_not_shown_twice() -> None:
    long = sheet(1, "\n\n" + "\n\n".join(f"Ledger line {n} of the first sheet." for n in range(90)))
    doc = report(markdown=long + "\n\n" + "\n\n".join(sheet(n) for n in range(2, 9)))
    reply = render_document(doc, query="harbour depth on page 1")
    assert "Ledger line 89 of" in reply and reply.count("Ledger line 3 of") == 1


def test_an_opening_that_runs_into_the_named_page_does_not_show_it_twice() -> None:
    cover = "<!-- page 1 -->\n\nHarbour report, cover sheet."
    ledger = "\n\n".join(f"Ledger line {n} of the second sheet." for n in range(90))
    pages = [cover, sheet(2, f"\n\n{ledger}"), *(sheet(n) for n in range(3, 12))]
    reply = render_document(report(markdown="\n\n".join(pages)), query="what is on page 2?")
    assert "cover sheet" in reply and "Ledger line 89 of" in reply
    assert reply.count("Survey remark 2.3 ") == 1


def test_a_gap_after_another_page_stays_when_the_named_page_ends_before_it() -> None:
    named = named_page(report().markdown, "harbour depth on page 9")
    gap = "[… 1,234 words skipped …]"
    other = f"[page 2]\n\nQuay wall rebuilt.\n\n{gap}"
    assert _less_named(other, named) == other
    assert gap not in _less_named(f"[page 9]\n\nSurvey remark 9.1\n\n{gap}", named)


@pytest.mark.parametrize("query", ["harbour depth remark", "harbour depth on page 70"])
def test_a_query_without_a_page_that_was_read_changes_nothing(query: str) -> None:
    assert NAMED not in render_document(report(), query=query)


def test_a_size_or_an_offset_leaves_the_named_page_out() -> None:
    query = "harbour depth on page 9"
    assert NAMED not in render_document(report(), query=query, max_chars=5000)
    assert NAMED not in render_document(report(), query=query, offset=100)


def test_a_range_is_shown_as_far_as_it_fits_and_a_blank_page_is_not() -> None:
    wide = named_page(report().markdown, "harbour depth on pages 9 to 18")
    assert wide.label.startswith("Pages 9-") and len(wide.text) <= 8000
    assert "Survey remark 18.0 " not in wide.text
    assert named_page("<!-- page 1 -->\n\n<!-- page 2 -->\n\nText.", "what is on page 1") == NONE


HERON = "Heron crane permit granted:\n\nYes\n\n| Berth | Depth |\n| --- | --- |\n| North | 7 m |"
QUILLFISH = f"{HERON.replace('Heron crane', 'Quillfish ferry')}\n| East | 12 m |"


def test_a_line_both_pages_hold_stays_with_the_other_page() -> None:
    extra = {9: f"\n\n{HERON}\n| South | 9 m |", 14: f"\n\n{QUILLFISH}"}
    text = "\n\n".join(sheet(n, extra.get(n, "")) for n in range(1, 21))
    query = "Compare page 9 with the Quillfish ferry permit granted berth depth"
    reply = render_document(report(markdown=text), query=query)
    passages, _, named = reply.partition(NAMED)
    assert QUILLFISH[QUILLFISH.index("|") :] in passages
    assert HERON in named and "Heron crane" not in passages


def test_a_value_the_named_page_holds_too_is_still_given_for_another_label() -> None:
    extra = {9: f"\n\n{HERON}", 14: "\n\nQuillfish ferry permit granted:\n\nYes"}
    text = "\n\n".join(sheet(n, extra.get(n, "")) for n in range(1, 21))
    query = "Compare page 9 with the Quillfish ferry permit granted"
    passages, _, named = render_document(report(markdown=text), query=query).partition(NAMED)
    assert re.search(r"Quillfish ferry permit granted:\n+Yes", passages)
    assert "Heron crane permit granted:\n\nYes" in named


def test_a_long_row_both_pages_hold_stays_with_the_other_page() -> None:
    row = "| North berth beside the old customs house | 7 m at low water |"
    named, _, passages = beside(
        f"<!-- page 1 -->\n\n{row}\n\nMore.\n\n<!-- page 2 -->\n\n{row}",
        "depth on page 1",
        "",
        f"[page 1]\n\n{row}\n\n[… 1 words skipped …]\n\n[page 2]\n\n{row}",
        30_000,
    )
    assert named.label.startswith("Page 1,") and passages == f"[page 2]\n\n{row}"


def test_gaps_around_the_passages_of_the_named_page_stay_true() -> None:
    markdown = "\n\n".join(f"<!-- page {n} -->\n\nLine {n}.\n\nEnd {n}." for n in (1, 2, 3))
    gap = "[… 5 words skipped …]"
    quoted = f"[page 1]\n\nLine 1.\n\n{gap}\n\n[page 2]\n\nLine 2.\n\n{gap}"
    *_, between = beside(markdown, "page 2", "", f"{quoted}\n\n[page 3]\n\nLine 3.", 30_000)
    assert between == f"[page 1]\n\nLine 1.\n\n{gap}\n\n[page 3]\n\nLine 3."
    *_, last = beside(markdown, "page 2", "", quoted, 30_000)
    assert last == "[page 1]\n\nLine 1."


def test_a_line_quoted_from_another_page_does_not_count_as_the_named_one() -> None:
    markdown = "<!-- page 1 -->\n\nGranted.\n\n<!-- page 2 -->\n\nGranted."
    named, *_ = beside(markdown, "granted on page 1", "", "[page 2]\n\nGranted.", 30_000)
    assert named.label.startswith("Page 1,")


def test_the_named_page_takes_only_the_room_the_reply_has_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    query = "harbour depth on page 9"
    low = render_document(report(), query=query, default_max_chars=4000)
    size = len(sheet(9, f"\n\n{FACT}")) + 2
    for room, shown in ((size, True), (size - 1, False)):
        named, *_ = beside(report().markdown, query, "Start.", "Other.", room + 12)
        assert bool(named.text) is shown
    monkeypatch.setattr("hearth.output.document.named_page.named_page", lambda *_: NONE)
    without = render_document(report(), query=query, default_max_chars=4000)
    assert NAMED not in low and len(low) == len(without)


def test_what_stands_beside_a_short_page_fits_the_room_the_reply_has_left() -> None:
    beside = "\n".join(["Navy", *(f"Filler row {n} of a side column." for n in range(120))])
    query = "Which shade does the glove come in?"
    assert "Navy" in render_document(short(beside), query=query)
    low = render_document(short(beside), query=query, default_max_chars=3000)
    assert "Navy" not in low and len(low) <= 3000


def test_a_line_both_a_short_page_and_its_side_column_hold_stays_in_the_main_text() -> None:
    doc = short("Permit:\nYes\nNavy").model_copy(update={"markdown": "# Glove\n\nYes\n\nNitrile."})
    main, _, _ = render_document(doc, query="Which shade is it?").partition(LABEL)
    assert "# Glove\n\nYes\n\nNitrile." in main


def short(beside: str, **update: object) -> Document:
    doc = page("https://example.org/glove", text="# Glove\n\nMade of nitrile for wet work.")
    return doc.model_copy(update={"meta": {META: beside}, **update})


def test_a_short_page_brings_everything_beside_its_main_text() -> None:
    beside = "\n".join(["Home", *(f"Row {n}" for n in range(40)), "Navy"])
    reply = render_document(short(beside), query="Which shade does the glove come in?")
    assert LABEL in reply and "\nNavy\n" in reply and "Row 39" in reply


def test_notices_and_menus_beside_a_short_page_stand_after_it_under_their_own_label() -> None:
    notice = "We use cookies. Manage your cookie preferences."
    menu = "[Shelf](https://example.org/shelf)"
    reply = render_document(short(f"{menu}\n{notice}"), query="Which shade is the glove?")
    main, _, beside = reply.partition(LABEL)
    assert "Made of nitrile" in main and notice not in main and "Shelf" not in main
    assert notice in beside and "Shelf" in beside


def test_beside_a_longer_page_only_matching_lines_stand() -> None:
    beside = "\n".join(["Navy", *(f"Filler row {n} of a long side column." for n in range(400))])
    assert len(beside) > 12_000
    reply = render_document(short(beside), query="Which shade does the glove come in?")
    assert "Navy" not in reply


def test_a_size_from_the_caller_keeps_the_lines_that_match() -> None:
    reply = render_document(short("Home\nNavy"), query="Which shade?", max_chars=5000)
    assert "Navy" not in reply
