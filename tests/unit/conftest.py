"""Unit tests never start the real recovery browser.

Browser recovery is on by default, and a fake that replaces only the ordinary reader still
leaves a blocked page to the recovery tier, which opens a real Chrome and resolves the
page's host. Here that attempt fails the test instead. A test about recovery replaces
`controller.read_with_artifact` itself; a test about something else states the setting it
means (`browser_recovery={"enabled": False}`). The real browser runs in tests/browser.
"""

import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from hearth.engine.challenge import controller
from hearth.engine.pdf import ocr as pdf_ocr
from hearth.models import Document

_REAL_WARM_UP = pdf_ocr.start_warm_up
PROBE_SECONDS = 120


@pytest.fixture(autouse=True)
def no_recovery_browser(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    started: list[str] = []

    async def refuse(url: str, **kwargs: Any) -> controller.RecoveryRead:
        started.append(url)
        failed = Document(url=url, final_url=url, status="error", fetched_at=datetime.now(UTC))
        return controller.RecoveryRead(failed)

    monkeypatch.setattr(controller, "read_with_artifact", refuse)
    yield
    if started:
        pytest.fail(f"A unit test started the real recovery browser for {started}")


@pytest.fixture(autouse=True)
def no_detached_ocr_warm_up(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A read that runs out of time must not start the detached OCR warm-up helper.

    The product starts at most one per hearth home, but every test has its own home, so a run
    of timed-out reads queued one helper (up to 300 s of macOS text recognition) per test.
    The reader calls `pdf_ocr.start_warm_up` through the module, so this stub reaches it; a
    test about the warm-up itself asks for `real_ocr_warm_up`. Undone after every test.
    """
    started: list[str] = []
    monkeypatch.setattr(pdf_ocr, "start_warm_up", lambda: started.append("started"))
    yield started


@pytest.fixture
def real_ocr_warm_up(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """The real `start_warm_up`; the test replaces the process start itself."""
    monkeypatch.delenv(pdf_ocr.NO_WARM_UP, raising=False)
    monkeypatch.setattr(pdf_ocr, "start_warm_up", _REAL_WARM_UP)
    return _REAL_WARM_UP


@pytest.fixture(scope="session")
def ocr_ready() -> None:
    """Once per session, and only when a selected test asks: does macOS text recognition answer?

    Recognition is a system service (a model compiler queues requests from every process),
    so its state is not the test's to control: a stalled queue made nine tests fail for 36
    minutes, and the first recognition of a process takes 30-35 s at times. A machine without
    OCR returns at once (the test itself says what it expects then). An answer that does not
    come in time skips with a stated reason; a wrong answer, or a helper that fails without
    waiting out the limit, is a real defect and fails.
    """
    reason = pdf_ocr.unavailable()
    if reason is not None:
        return
    text, seconds = pdf_ocr.sample_check(PROBE_SECONDS)
    if text is None and seconds >= PROBE_SECONDS - 1:
        message = (
            f"macOS text recognition did not answer in {PROBE_SECONDS} s on this machine; "
            "this is the system service, not a test failure, and `hearth doctor` shows its state."
        )
        warnings.warn(f"OCR tests skipped: {message}", stacklevel=1)
        pytest.skip(message)
    # No text well before the limit means the helper process itself failed: a real defect.
    assert text is not None, (
        f"OCR sample check failed after {seconds} s without waiting out the limit"
    )
    assert text == pdf_ocr.SAMPLE, (
        f"OCR sample check read the wrong text after {seconds} s: {text!r}"
    )
