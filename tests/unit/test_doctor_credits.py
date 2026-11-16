import pytest

from hearth import doctor
from hearth.config import Settings
from hearth.fallback.report import CreditStatus


async def test_interrupted_paid_calls_are_counted_not_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Interrupted calls already count toward the cap at their estimate; nothing is broken.
    async def status(settings: object) -> CreditStatus:
        return CreditStatus(enabled=True, month="2026-11", used=3, reserved=3, uncertain=3, cap=200)

    monkeypatch.setattr(doctor, "credit_status", status)
    check = await doctor._credit_check(Settings())
    assert check.passed
    assert "3 interrupted request(s) counted at their estimate" in check.detail
