"""A short page that tells the reader to wait for its text says so, and how to read it again."""

import pytest

from hearth.engine.extract.wait_notice import WAIT_TEXT, asks_to_wait
from hearth.output.document import render_header
from tests.support.shop_page import reading

WARNING = "still_loading"
NOTICE_UK = (
    "Відбувається підготовка розкладу! Зачекайте кілька секунд, поки сторінка завантажиться."
)
NOTICE_EN = "Preparing the timetable. Please wait a few seconds until the page has loaded."


def page(notice: str, extra: str = "") -> str:
    return (
        "<html><head><title>Bus timetable</title></head><body><header><a href='/'>Home</a></header>"
        f"<main><h1>Bus timetable</h1><p>{notice}</p>{extra}</main></body></html>"
    )


@pytest.mark.parametrize("notice", [NOTICE_UK, NOTICE_EN, "Подождите, страница загружается."])
def test_a_thin_page_that_asks_the_reader_to_wait_is_still_loading(notice: str) -> None:
    doc = reading(page(notice))
    assert doc.ok and WARNING in doc.diagnostics.warnings
    header = render_header(doc)
    assert "Still loading" in header and "fresh=true" in header
    assert "empty, an error page" not in header


def test_a_page_with_its_text_is_not_still_loading_because_a_sentence_says_wait() -> None:
    body = "".join(
        f"<p>Section {i}: the route runs every ten minutes from six to nine, then every "
        "twenty minutes until midnight, and the last bus waits at the terminus.</p>"
        for i in range(12)
    )
    doc = reading(page("Please wait for the next bus at the marked stop.", body))
    assert WARNING not in doc.diagnostics.warnings


def test_a_thin_page_without_such_words_keeps_the_thin_content_note() -> None:
    doc = reading(page("The depot is closed today."))
    assert WARNING not in doc.diagnostics.warnings and "thin_content" in doc.diagnostics.warnings


def test_only_a_short_line_counts_as_the_pages_message() -> None:
    long_line = "The timetable below is rarely wrong. " * 12 + "Please wait for the bus."
    assert not asks_to_wait(long_line)
    assert asks_to_wait(NOTICE_EN) and asks_to_wait(f"Intro\n\n{NOTICE_UK}\n\nMore")


@pytest.mark.parametrize(
    "notice",
    [
        "Loading table data...",
        "Loading country data\u2026",
        "Loading the timetable ...",
        "Загрузка данных...",
    ],
)
def test_a_line_that_names_what_is_being_loaded_says_the_page_is_not_finished(notice: str) -> None:
    # 2026-12-22: a dashboard was read as its filters and "Loading table data..." (28 words).
    assert asks_to_wait(f"Filter by year\n\n2025\n\n{notice}\n\nMade by a studio")
    assert WARNING in reading(page(notice)).diagnostics.warnings


@pytest.mark.parametrize(
    "line",
    [
        "Loading...",  # judged with the rest of the page (page_completeness.py)
        "Loading comments...",  # a widget below the text
        "Loading more posts...",
        "Loading dock rules",
        "Loading the van took an hour. We left at noon...",
        "The crew is loading table data...",
    ],
)
def test_a_line_about_loading_that_is_no_such_message_does_not_count(line: str) -> None:
    assert not asks_to_wait(line)


def test_the_pattern_is_usable_by_the_pages_own_script() -> None:
    # The settle script builds a JavaScript RegExp from the same text: no Python-only syntax.
    assert "(?P<" not in WAIT_TEXT and "(?i" not in WAIT_TEXT
