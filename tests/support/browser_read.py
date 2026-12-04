"""Install a test's browser read on the reader used by the engine."""

from collections.abc import Awaitable, Callable

import pytest

from hearth.engine import Engine
from hearth.engine.result import ScrapeResult


def install_browser_read(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, read: Callable[..., Awaitable[ScrapeResult]]
) -> None:
    monkeypatch.setattr(engine.browser_reader, "read", read)
