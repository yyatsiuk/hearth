"""Which requests keep an empty page open for its text."""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from hearth.engine.browser import late_text, page_read
from hearth.engine.browser.late_text import LateText, PageActivity, behind_window, without_text
from hearth.models import BlockInfo, Document


class Session:
    def __init__(self) -> None:
        self.handlers: dict[str, Callable[[dict[str, Any]], None]] = {}

    def on(self, event: str, handler: Callable[[dict[str, Any]], None]) -> None:
        self.handlers[event] = handler

    def sent(self, identifier: str, kind: str, frame: str = "main") -> None:
        self.handlers["Network.requestWillBeSent"](
            {"requestId": identifier, "type": kind, "frameId": frame}
        )

    def ended(self, identifier: str, how: str = "loadingFinished") -> None:
        self.handlers[f"Network.{how}"]({"requestId": identifier})


@pytest.fixture
def page() -> tuple[Session, PageActivity]:
    session, activity = Session(), PageActivity()
    activity.watch(session, "main")  # type: ignore[arg-type]
    session.sent("first", "Document")
    session.ended("first")
    return session, activity


def test_the_page_itself_is_not_something_it_still_waits_for(page) -> None:
    _, activity = page
    assert not activity.busy and not activity.answered_since(0)


@pytest.mark.parametrize("kind", ["XHR", "Fetch", "Script", "Document"])
def test_a_later_request_counts_while_open_and_just_after_its_answer(page, kind: str) -> None:
    session, activity = page
    session.sent("later", kind)
    assert activity.busy and activity.replacing is (kind == "Document")
    session.ended("later")
    assert activity.busy and activity.answered_since(0) and not activity.replacing


def test_a_refused_request_an_image_and_another_frame_do_not_count(page) -> None:
    session, activity = page
    session.sent("refused", "Fetch")
    session.ended("refused", "loadingFailed")
    session.sent("picture", "Image")
    session.sent("framed", "Fetch", frame="advert")
    assert not activity.busy


def reading(kind: str = "") -> Document:
    block = BlockInfo(kind=kind, evidence="invented", suggestion="none") if kind else None
    return Document(
        url="https://example.org/a",
        final_url="https://example.org/a",
        status="consent_wall" if kind else "ok",
        block=block,
        fetched_at=datetime.now(UTC),
    )


def far() -> float:
    return time.monotonic() + 30


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(late_text, "QUIET_S", 0.2)
    monkeypatch.setattr(late_text, "MAX_WAIT_S", 0.6)


def test_a_page_that_shows_only_a_consent_window_may_still_get_its_text() -> None:
    wall = reading("consent_required")
    assert without_text(wall) and behind_window(wall)
    assert not without_text(reading()) and not without_text(reading("login_required"))


async def test_behind_a_window_the_read_waits_until_the_page_is_quiet(page, quick) -> None:
    session, activity = page
    captured = time.monotonic()
    session.sent("data", "XHR")

    async def answer() -> None:
        await asyncio.sleep(0.15)
        session.ended("data")

    task = asyncio.create_task(answer())
    late = LateText(None, activity, 8.0)  # type: ignore[arg-type]
    assert await late.quieted(captured, far)
    assert not activity.busy
    await task


async def test_a_window_on_a_quiet_page_is_not_waited_for(page, quick) -> None:
    _, activity = page
    late = LateText(None, activity, 8.0)  # type: ignore[arg-type]
    assert not await late.quieted(time.monotonic(), far)


async def test_a_page_that_never_goes_quiet_is_read_once_more_and_no_longer(page, quick) -> None:
    session, activity = page
    captured = time.monotonic()
    session.sent("data", "XHR")
    session.ended("data")
    session.sent("endless", "Fetch")
    late = LateText(None, activity, 8.0)  # type: ignore[arg-type]
    assert await late.quieted(captured, far)
    session.sent("more", "XHR")
    session.ended("more")
    assert not await late.quieted(captured, far)


async def test_the_open_page_is_read_again_when_its_text_came_behind_the_window(
    page, quick
) -> None:
    session, activity = page
    captured = time.monotonic()
    session.sent("data", "XHR")
    session.ended("data")
    opened = SimpleNamespace(page=None, reader=SimpleNamespace(activity=activity), deadline=far())
    first = page_read._Reading(reading("consent_required"), None, captured)  # type: ignore[arg-type]

    async def read_again() -> page_read._Reading:
        return page_read._Reading(reading(), None, time.monotonic())  # type: ignore[arg-type]

    result = await page_read._with_late_text(opened, first, 0.0, 8.0, read_again)  # type: ignore[arg-type]
    assert result.document.ok
