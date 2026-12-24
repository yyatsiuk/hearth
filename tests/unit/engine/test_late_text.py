"""Which requests keep an empty page open for its text."""

from collections.abc import Callable
from typing import Any

import pytest

from hearth.engine.browser.late_text import PageActivity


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
