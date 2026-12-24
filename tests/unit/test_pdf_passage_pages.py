"""Passages from a long PDF name their pages, count words the way the header does, and say
which pages were searched."""

import re
from datetime import UTC, datetime

import pytest

from hearth.answers.passages.counts import visible_words
from hearth.engine.content import content_units, word_count
from hearth.models import Diagnostics, DocStats, Document
from hearth.output.render import render_document
from tests.support.passages_only import passages_only

_SKIPPED = re.compile(r"^\[… ([\d,]+) words skipped …\]$", re.M)
_SHOWN = re.compile(r"showing about ([\d,]+) of ([\d,]+) words")


def _page(number: int, *extra: str, opening: str = "") -> str:
    rows = "\n".join(f"| Day {n} | {n}:00 to {n + 6}:00 |" for n in range(1, 9))
    parts = [
        f"<!-- page {number} -->",
        *([opening] if opening else []),
        f"The reading room on level {number} opens early and closes in the evening.",
        "| Day | Hours |\n| --- | --- |\n" + rows,
        "- Bring a library card.\n- Silence is kept on the upper floors.",
        *extra,
    ]
    return "\n\n".join(parts)


def _timetable_document(
    pages: int = 40,
    extra: dict[int, str] | None = None,
    warnings: tuple[str, ...] = (),
    opening: dict[int, str] | None = None,
) -> Document:
    extra, opening = extra or {}, opening or {}
    texts = [
        _page(n, *([extra[n]] if n in extra else []), opening=opening.get(n, ""))
        for n in range(1, pages + 1)
    ]
    markdown = "\n\n".join(texts)
    # The reader counts each page's own text: its page marker is not a word.
    words = sum(content_units(re.sub(r"<!-- page \d+ -->", "", text)) for text in texts)
    counted = DocStats(words=words, chars=len(markdown), pages=pages)
    return Document(
        url="https://example.com/timetable.pdf",
        final_url="https://example.com/timetable.pdf",
        status="ok",
        content_type="pdf",
        tier="direct",
        markdown=markdown,
        stats=counted,
        diagnostics=Diagnostics(warnings=warnings),
        fetched_at=datetime(2026, 12, 19, tzinfo=UTC),
    )


def _body(reply: str) -> str:
    inside = reply.split("--- page content", maxsplit=1)[1]
    return inside.split("--- end of page content", maxsplit=1)[0]


def test_each_passage_of_a_pdf_names_its_page(monkeypatch: pytest.MonkeyPatch) -> None:
    passages_only(monkeypatch)
    doc = _timetable_document(
        extra={
            3: "The quartz collection is catalogued by hand.",
            17: "Marmalade jars are shelved beside the atlases.",
            38: "A zeppelin model hangs above the stairs.",
        }
    )
    body = _body(render_document(doc, query="quartz marmalade zeppelin"))
    for page, word in ((3, "quartz"), (17, "Marmalade"), (38, "zeppelin")):
        label = f"[page {page}]"
        assert label in body
        assert body.index(label) < body.index(word)
        # The label opens its passage: nothing from another page stands between them.
        assert "[page" not in body[body.index(label) + len(label) : body.index(word)]


def test_a_page_label_costs_no_words_and_no_room() -> None:
    doc = _timetable_document(extra={3: "The quartz collection is catalogued by hand."})
    reply = render_document(doc, 400, query="quartz")
    assert len(_body(reply).strip()) <= 400


def test_skipped_words_and_shown_words_add_up_to_the_page_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    # Words before the first passage and after the last carry no marker, so the passages open
    # the first page and close the last.
    doc = _timetable_document(
        opening={1: "The quartz collection is catalogued by hand."},
        extra={40: "A zeppelin model hangs above the stairs."},
    )
    reply = render_document(doc, query="quartz zeppelin")
    shown, total = (int(n.replace(",", "")) for n in _SHOWN.search(reply).groups())  # type: ignore[union-attr]
    skipped = sum(int(n.replace(",", "")) for n in _SKIPPED.findall(reply))
    assert total == doc.stats.words
    assert skipped + shown == total


def test_markers_count_words_not_table_pipes_rules_or_page_comments() -> None:
    page = _page(5)
    assert word_count(page) == visible_words(re.sub(r"<!-- page 5 -->", "", page))
    assert word_count("<!-- page 12 (OCR) -->") == 0
    assert word_count("<!-- table data rows 2-4 on page 12 -->") == 0
    assert word_count("| a | b |\n| --- | --- |\n| 1 | 2 |") == 4
    assert word_count("# Title\n\n- one\n- two") == 3


def test_a_complete_pdf_search_says_how_many_pages_it_searched() -> None:
    doc = _timetable_document(pages=357, extra={300: "The quartz collection is on page 300."})
    first = render_document(doc, query="quartz").split("--- page content")[0]
    assert re.search(
        r'Passages for "quartz" · showing about [\d,]+ of [\d,]+ words · searched all 357 pages\.',
        first,
    )


def test_a_partial_search_keeps_the_page_range_and_the_next_page_it_already_names() -> None:
    doc = _timetable_document(pages=40, warnings=("pdf_partial", "pdf_time_limit"))
    doc = doc.model_copy(
        update={
            "meta": {
                "pdf_search": "true",
                "pdf_pages": "480",
                "pdf_first_page": "1",
                "pdf_last_page": "40",
            }
        }
    )
    head = render_document(doc, query="quartz").split("--- page content")[0]
    assert "only pages 1-40 of 480 were searched for the query" in head
    assert "Continue with first_page=41" in head
    assert "searched all" not in head
