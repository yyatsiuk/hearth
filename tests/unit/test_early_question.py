"""Which calls may be answered early, and which passage is one to answer with."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from hearth.config import EarlyAnswersSettings, Settings
from hearth.daemon.early_reads import _asked, standing_passage
from hearth.models import ScrapeOptions
from hearth.reading.early_answer import (
    EarlyAnswer,
    early_answer,
    read_key,
    render_of,
    rendering,
)
from hearth.reading.focus import Export, Focus, exporting, focused
from hearth.tools.requests import ScrapeRequest
from tests.support.early_calls import ANSWER, PAGE, QUESTION, page, tool_call

FOCUS = Focus(QUESTION, 30_000)


def request(**fields: Any) -> ScrapeRequest:
    options = ScrapeOptions(**fields.pop("options", {}))
    return cast(
        ScrapeRequest,
        SimpleNamespace(
            **{"options": options, "save_to": None, "browser": "auto", "url": PAGE} | fields
        ),
    )


def test_the_passage_must_hold_text_and_enough_of_the_question() -> None:
    filler = "The harbour office answers letters."
    assert standing_passage(FOCUS, page(f"# Ferry\n\n{filler}\n\n{ANSWER}")) is not None
    assert standing_passage(FOCUS, page(f"# Ferry\n\n{filler}")) is None
    heading = "## Evening ferry from the north pier: when does it leave"
    assert standing_passage(FOCUS, page(heading)) is None


def test_an_ordinary_question_may_be_answered_early() -> None:
    with tool_call(), focused(QUESTION, 30_000):
        assert _asked(request()) == FOCUS
        assert _asked(request(options={"fresh": True})) == FOCUS


@pytest.mark.parametrize(
    "fields",
    [
        {"browser": "connected"},
        {"url": "https://reader:secret@docs.example.org/ferry"},
        {"save_to": "page.md"},
        {"options": {"screenshots": True}},
        {"options": {"include_images": True}},
        {"options": {"wait_for": "main"}},
    ],
)
def test_other_calls_wait_for_the_page(fields: dict[str, Any]) -> None:
    with tool_call(), focused(QUESTION, 30_000):
        assert _asked(request(**fields)) is None


def test_a_call_without_a_question_or_from_an_offset_waits_for_the_page() -> None:
    with tool_call(json_output=True), focused(QUESTION, 30_000):
        assert _asked(request()) is None
    with tool_call():
        assert _asked(request()) is None
        with focused(QUESTION, 30_000, start=400):
            assert _asked(request()) is None
        with focused(QUESTION, 30_000), exporting(Export("", "csv")):
            assert _asked(request()) is None
    with focused(QUESTION, 30_000):
        assert _asked(request()) is None, "a batch or evidence page is not a scrape call"


async def test_only_the_render_of_the_asked_page_may_answer() -> None:
    import asyncio  # noqa: PLC0415

    slot = EarlyAnswer(lambda _: None, asyncio.get_running_loop().create_future())
    token = early_answer.set(slot)
    try:
        with render_of(PAGE):
            assert rendering() is None, "the ladder has not named the page yet"
        slot.key = read_key(PAGE, ScrapeOptions(), "")
        assert rendering() is None, "a comparison or an adapter request is not the page"
        with render_of("https://archive.example.org/copy"):
            assert rendering() is None
        with render_of(PAGE):
            assert rendering() is slot
            slot.offer(page(ANSWER))
            assert rendering() is None
    finally:
        early_answer.reset(token)


def test_the_setting_turns_it_off_and_leaves_the_fingerprint_alone() -> None:
    off = Settings(early_answers=EarlyAnswersSettings(enabled=False))
    assert Settings().early_answers.enabled and not off.early_answers.enabled
    assert off.policy_hash == Settings().policy_hash
