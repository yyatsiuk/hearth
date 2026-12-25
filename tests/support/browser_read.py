"""Install a test's browser read on the reader used by the engine."""

from collections.abc import Awaitable, Callable

import pytest

from hearth.engine import Engine
from hearth.engine.result import ScrapeResult


def install_browser_read(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, read: Callable[..., Awaitable[ScrapeResult]]
) -> None:
    async def to_the_browser(*_: object) -> None:
        """The fake browser answers for an archive's copies too; nothing asks the archive."""

    monkeypatch.setattr(engine.browser_reader, "read", read)
    monkeypatch.setattr(engine.http_first, "stored_copy", to_the_browser)
