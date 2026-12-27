"""Which requests keep an empty page open for its text."""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from hearth.engine.browser import late_text, page_read
from hearth.engine.browser.late_text import (
    LateText,
    PageActivity,
    behind_window,
    only_a_frame,
    without_text,
)
from hearth.models import BlockInfo, Diagnostics, Document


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


def reader_of(activity: PageActivity) -> SimpleNamespace:
    return SimpleNamespace(activity=activity, own_data=lambda since: "none")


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
    late = LateText(None, activity, lambda since: "none", 8.0)  # type: ignore[arg-type]
    assert await late.quieted(captured, far)
    assert not activity.busy
    await task


async def test_a_window_on_a_quiet_page_is_not_waited_for(page, quick) -> None:
    _, activity = page
    late = LateText(None, activity, lambda since: "none", 8.0)  # type: ignore[arg-type]
    assert not await late.quieted(time.monotonic(), far)


async def test_a_page_that_never_goes_quiet_is_read_once_more_and_no_longer(page, quick) -> None:
    session, activity = page
    captured = time.monotonic()
    session.sent("data", "XHR")
    session.ended("data")
    session.sent("endless", "Fetch")
    late = LateText(None, activity, lambda since: "none", 8.0)  # type: ignore[arg-type]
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
    opened = SimpleNamespace(page=None, reader=reader_of(activity), deadline=far())
    first = page_read._Reading(reading("consent_required"), None, captured)  # type: ignore[arg-type]

    async def read_again() -> page_read._Reading:
        return page_read._Reading(reading(), None, time.monotonic())  # type: ignore[arg-type]

    result = await page_read._with_late_text(opened, first, 0.0, 8.0, read_again)  # type: ignore[arg-type]
    assert result.document.ok


def frame(*warnings: str) -> Document:
    return reading().model_copy(update={"diagnostics": Diagnostics(warnings=warnings)})


def test_a_line_of_a_page_that_shows_more_is_only_its_frame() -> None:
    assert only_a_frame(frame("thin_content", "distill_low_confidence"))
    # Read from hidden text: the page showed almost nothing yet.
    assert only_a_frame(frame("hidden_text"))
    # A short page whose every word was kept is finished, and so is a long one.
    assert not without_text(frame("thin_content"))
    assert not without_text(frame("distill_low_confidence"))


class Growing(LateText):
    """A page whose shown length follows a list, one entry a look."""

    def __init__(self, activity: PageActivity, lengths: list[int]) -> None:
        super().__init__(None, activity, lambda since: "none", 1.5)  # type: ignore[arg-type]
        self.lengths = lengths

    async def _sample(self) -> list[float] | None:
        return [1.0, self.lengths.pop(0) if len(self.lengths) > 1 else self.lengths[0]]


@pytest.mark.parametrize(
    ("lengths", "filled"), [([900, 1300, 4100], True), ([900, 1300], False), ([900], False)]
)
async def test_a_frame_is_read_again_once_it_is_filled(page, quick, lengths, filled) -> None:
    session, activity = page
    session.sent("data", "XHR")
    late = Growing(activity, lengths)
    assert await late.filled(time.monotonic(), far) is filled


async def test_a_frame_may_take_the_whole_settle_time(page, monkeypatch) -> None:
    session, activity = page
    session.sent("table", "XHR")
    monkeypatch.setattr(late_text, "MAX_WAIT_S", 0.2)
    assert await Growing(activity, [900] * 6 + [4100]).filled(time.monotonic(), far)


async def test_text_that_came_while_the_frame_was_read_is_seen_at_the_first_look(
    page, quick
) -> None:
    _, activity = page  # quiet again by then: nothing more comes
    assert await Growing(activity, [4100]).filled(time.monotonic(), far, shown=900)
    assert not await Growing(activity, [1300]).filled(time.monotonic(), far, shown=900)


async def test_the_time_a_grown_frame_took_to_read_is_not_spent_waiting(page, quick) -> None:
    session, activity = page
    session.sent("data", "XHR")
    late = Growing(activity, [900, 1500])  # its limit is 1.5 s
    assert await late.filled(time.monotonic(), far)
    await asyncio.sleep(1.4)
    late.read_again()
    late.lengths = [1500] * 5 + [4100]
    assert await late.filled(time.monotonic(), far)
    # Once only, up to the limit itself: a page that keeps growing is not held for good.
    await asyncio.sleep(1.4)
    late.read_again()
    late.lengths = [4100] * 5 + [9000]
    assert not await late.filled(time.monotonic(), far)


@pytest.mark.parametrize(("ends", "seconds"), [("came", 0.4), ("open", 0.8)])
async def test_a_page_that_began_to_draw_is_read_after_its_own_data(
    page, quick, ends, seconds
) -> None:
    session, activity = page
    session.sent("data", "XHR")
    looks = iter(["open", "open"])
    late = Growing(activity, [0, 300])
    late._own_data = lambda since: next(looks, ends)  # type: ignore[assignment,return-value]
    start = time.monotonic()
    assert await late.came(start, far)
    assert 0.25 < time.monotonic() - start < seconds + 0.2


async def test_a_frame_on_a_quiet_page_is_not_waited_for(page, quick) -> None:
    _, activity = page
    assert not await Growing(activity, [900, 4100]).filled(time.monotonic(), far)


async def test_a_frame_stays_the_answer_when_a_wall_comes_after_it(
    page, quick, monkeypatch
) -> None:
    session, activity = page
    session.sent("data", "XHR")
    opened = SimpleNamespace(page=None, reader=reader_of(activity), deadline=far())
    first = page_read._Reading(
        frame("thin_content", "distill_low_confidence"),
        None,  # type: ignore[arg-type]
        time.monotonic(),
    )
    monkeypatch.setattr(page_read, "LateText", lambda *_: Growing(activity, [900, 4100]))

    async def read_again() -> page_read._Reading:
        return page_read._Reading(reading("login_required"), None, time.monotonic())  # type: ignore[arg-type]

    result = await page_read._with_late_text(opened, first, 0.0, 8.0, read_again)  # type: ignore[arg-type]
    assert result is first


@pytest.mark.parametrize(("ends", "read_again"), [("came", True), ("open", False)])
async def test_a_short_page_waits_once_for_its_own_data(page, quick, ends, read_again) -> None:
    _, activity = page
    looks = iter(["open", "open"])
    late = LateText(None, activity, lambda since: next(looks, ends), 8.0)  # type: ignore[arg-type]
    assert await late.data_came(time.monotonic(), far) is read_again
    assert not await late.data_came(time.monotonic(), far)


async def test_a_short_page_with_no_request_open_is_not_waited_for(page, quick) -> None:
    _, activity = page
    late = LateText(None, activity, lambda since: "none", 8.0)  # type: ignore[arg-type]
    start = time.monotonic()
    assert not await late.data_came(start, far) and time.monotonic() - start < 0.05
