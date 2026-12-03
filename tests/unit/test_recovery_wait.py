"""The recovery browser waits for a check to clear as long as checks were seen to clear.

docs/DESIGN.md section 5, Failing fast. A Broadway Direct and a congress.gov page took 28 s
to fail on 2026-11-26: the recovery browser waited the full 15 s for a "Just a moment"
check that never cleared. Every check measured clearing did so within 7.1 s.
"""

from types import SimpleNamespace

import pytest

from hearth.config import Settings, SettleSettings
from hearth.engine.browser.settle import SettleResult
from hearth.engine.browser_recovery import reader
from hearth.models import ScrapeOptions


async def _waits(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> SettleSettings:
    received: list[SettleSettings] = []

    async def settle(page: object, given: SettleSettings, **kwargs: object) -> SettleResult:
        assert page == "page" and kwargs["stop_on_check"] is not None
        received.append(given)
        return SettleResult(10, frozenset())

    monkeypatch.setattr(reader, "settle", settle)
    guard = SimpleNamespace(response=None)
    await reader.settle_after_navigation("page", guard, settings, 1e9, ScrapeOptions())  # type: ignore[arg-type]
    assert len(received) == 1
    return received[0]


async def test_a_check_is_waited_for_at_most_as_long_as_checks_took_to_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given = await _waits(monkeypatch, Settings())
    assert given.challenge_max_s == reader.RECOVERY_CHECK_S == 8.0
    # Every other wait of settling is the ordinary reader's.
    assert given.model_dump(exclude={"challenge_max_s"}) == Settings().settle.model_dump(
        exclude={"challenge_max_s"}
    )


async def test_a_shorter_configured_wait_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    given = await _waits(monkeypatch, Settings(settle={"challenge_max_s": 3.0}))
    assert given.challenge_max_s == 3.0
