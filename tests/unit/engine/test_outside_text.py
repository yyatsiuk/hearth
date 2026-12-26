"""A read with a query also searches the text of the page outside its main text."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from hearth.daemon.tool_support import ToolCall
from hearth.engine.document.outside_text import META, outside_text, with_outside_text
from hearth.engine.http_first.extract import read_plain
from hearth.models import Document, ScrapeOptions
from hearth.output.document.outside import LABEL
from hearth.output.render import render_document
from hearth.reading.focus import focused
from hearth.request_context import glancing
from tests.support.fake_engine import page as made
from tests.unit.engine.test_http_first_extract import PROSE, page, response

HTML = page(
    "<nav><a href='/a'>Home</a> <a href='/b'>Pricing guide</a></nav>"
    f"<main><h1>Failover guide</h1>{PROSE}</main>"
    "<footer><p>The harbour office opens at 7:45 on weekdays.</p>"
    "<p>We use cookies to improve your experience and measure harbour office visits.</p>"
    "</footer>"
)


@pytest.fixture
def longer_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """The choice of lines, as beside a page too long to be shown whole; test_asked_parts_whole.py
    covers a short one, whose outside text is all shown."""
    monkeypatch.setattr("hearth.output.document.read_on.all_outside", lambda doc, room: "")


def read(options: ScrapeOptions | None = None) -> Document:
    return read_plain(response(HTML), options or ScrapeOptions())


def with_rest() -> Document:
    with focused("when does the harbour office open", 30_000):
        return with_outside_text(read(), ScrapeOptions(), read)


@pytest.mark.usefixtures("longer_page")
def test_a_query_finds_the_fact_in_the_footer_and_says_where_it_stood() -> None:
    document = with_rest()
    assert "7:45" not in document.markdown and "7:45" in document.meta[META]
    reply = render_document(document, query="when does the harbour office open")
    _, _, outside = reply.partition(LABEL)
    assert "opens at 7:45 on weekdays" in outside
    assert "cookies" not in outside and "Pricing guide" not in outside


def test_a_reply_without_a_query_and_the_main_text_stay_as_they_were() -> None:
    document, before = with_rest(), read()
    assert document.markdown == before.markdown and document.stats == before.stats
    assert LABEL not in render_document(document) and "7:45" not in render_document(document)


def test_passages_of_the_main_text_are_the_same_with_and_without_the_text_outside() -> None:
    query = "what promotes the standby at the harbour office"
    before, _, _ = render_document(read(), query=query).partition("\n--- end of page content")
    after, _, _ = render_document(with_rest(), query=query).partition("\n--- end of page content")

    def text(reply: str) -> str:
        return reply.partition("--- page content")[2].partition("\n")[2]

    assert text(before) == text(after) != ""


@pytest.mark.usefixtures("longer_page")
def test_a_cookie_notice_answers_only_a_question_about_cookies() -> None:
    notice = "We use 212 cookies. Manage your cookie preferences for the harbour office."
    assert not outside_of(notice, "harbour office preferences")
    assert "212 cookies" in outside_of(notice, "how many cookies does the harbour office use")


def outside_of(lines: str, query: str, limit: int | None = None) -> str:
    document = made("https://example.com/guide", text="# Tide\n\nThe tide turns twice a day.")
    document = document.model_copy(update={"meta": {META: lines}})
    return render_document(document, limit, query=query).partition(LABEL)[2]


@pytest.mark.usefixtures("longer_page")
def test_menus_and_lines_that_share_one_word_do_not_fill_the_reply() -> None:
    menu = "[Harbour office](https://example.com/h) [Harbour tours](https://example.com/t)"
    assert not outside_of(menu + "\nThe office is closed.", "harbour office phone number")
    post = "[Harbour office gets a new phone number](https://example.com/p)"
    assert "gets a new phone number" in outside_of(post, "harbour office phone number")


@pytest.mark.usefixtures("longer_page")
def test_a_short_label_brings_the_line_that_follows_it() -> None:
    assert "555-0100" in outside_of("Harbour office\n555-0100 ext. 2", "harbour office telephone")
    assert "555-0100" not in outside_of("Harbour office\n\n555-0100", "harbour office telephone")


@pytest.mark.usefixtures("longer_page")
def test_a_labelled_value_needs_only_its_label_in_the_question() -> None:
    facts = "**Depth** 42 m\n**Owner** Reed Trust\nHeight: 9 m\nWe asked about depth."
    reply = outside_of(facts, "depth and height of the harbour")
    assert "42 m" in reply and "9 m" in reply
    assert "Reed Trust" not in reply and "We asked" not in reply
    # The main text speaks of the tide itself, so one shared word says little.
    assert not outside_of("**Tide** tables for sale", "tide at the harbour")


def reply_to(query: str, lines: str) -> str:
    document = made("https://example.com/guide", text="# Tide\n\nThe tide turns twice a day.")
    return render_document(document.model_copy(update={"meta": {META: lines}}), query=query)


def test_a_reply_never_denies_what_it_shows_from_outside() -> None:
    reply = reply_to("depth", "**Depth** 42 m\n**Owner** Reed Trust")
    assert "42 m" in reply.partition(LABEL)[2]
    assert "Nothing matched" not in reply
    assert (
        'does not contain "depth"; matching lines from outside the main text are shown last.'
        in reply
    )
    # Nothing beside the page holds the word: the denial stands. The label's own words do not count.
    assert "Nothing matched the query" in reply_to("footer", "**Depth** 42 m")
    assert "Nothing matched the query" in reply_to("salinity", "**Depth** 42 m")


def test_the_text_outside_respects_the_callers_limit() -> None:
    line = "The harbour office opens at 7:45 on weekdays."
    assert outside_of(line, "harbour office opens", 200)
    assert not outside_of(line, "harbour office opens", 40)


def test_text_the_main_reading_holds_is_not_kept_twice() -> None:
    main = "# Guide\n\nRead the [tide table](https://example.com/t) first, then sail."
    full = f"Skip\n\n{main}\n\n- tide table\n\nPrinted in 1987"
    assert outside_text(full, main) == "Skip\n\nPrinted in 1987"


@pytest.mark.parametrize("change", [{"mode": "full"}, {"screenshots": True}])
def test_only_a_read_of_the_main_text_keeps_it(change: dict[str, object]) -> None:
    options = ScrapeOptions().model_copy(update=change)
    with focused("when does the harbour office open", 30_000):
        assert META not in with_outside_text(read(), options, read).meta


def test_a_read_that_no_question_waits_for_reads_the_page_once() -> None:
    views: list[ScrapeOptions] = []

    def again(options: ScrapeOptions) -> Document:
        views.append(options)
        return read(options)

    assert META not in with_outside_text(read(), ScrapeOptions(), again).meta
    assert not views


def test_a_glance_does_not_pay_for_it() -> None:
    token = glancing.set(True)
    try:
        assert META not in with_rest().meta
    finally:
        glancing.reset(token)


async def test_the_json_of_a_read_does_not_carry_it() -> None:
    body = cast("Any", SimpleNamespace(json_output=True))
    call = ToolCall(body, cast("Any", None), cast("Any", None))
    reply = await call.model_reply(with_rest(), lambda: "")
    assert "Failover guide" in reply.text
    assert META not in reply.text and "7:45" not in reply.text
