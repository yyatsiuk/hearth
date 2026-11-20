"""Unit tests never start the real recovery browser.

Browser recovery is on by default, and a fake that replaces only the ordinary reader still
leaves a blocked page to the recovery tier, which opens a real Chrome and resolves the
page's host. Here that attempt fails the test instead. A test about recovery replaces
`controller.read_with_artifact` itself; a test about something else states the setting it
means (`browser_recovery={"enabled": False}`). The real browser runs in tests/browser.
"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from hearth.engine.browser_recovery import controller
from hearth.models import Document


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
