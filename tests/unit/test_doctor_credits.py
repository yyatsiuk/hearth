import pytest

from hearth.config import Settings
from hearth.fallback.report import CreditStatus, render_credits
from hearth.setup import doctor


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


def test_paid_recovery_uses_only_charges_from_calls_with_recorded_outcomes() -> None:
    report = CreditStatus(
        enabled=True,
        month="2026-11",
        cap=200,
        used=15,
        calls=7,
        recovered=2,
        measured_calls=4,
        measured_credits=6,
    )
    for enabled in (True, False):
        text = render_credits(report.model_copy(update={"enabled": enabled}))
        assert "2 of 4 tracked reads recovered" in text
        assert "6 settled credits" in text and "3.00 credits per recovery" in text
        assert "3 ledger entries without a recorded outcome" in text


@pytest.mark.parametrize(
    ("recovered", "unresolved", "detail"),
    [(0, 0, "0 of 3 tracked reads recovered"), (1, 1, "1 tracked charge unresolved")],
)
def test_no_unit_cost_for_zero_recoveries_or_an_unknown_charge(
    recovered: int, unresolved: int, detail: str
) -> None:
    report = CreditStatus(
        enabled=True,
        month="2026-11",
        cap=20,
        calls=3,
        measured_calls=3,
        recovered=recovered,
        measured_credits=4,
        unresolved_measured=unresolved,
    )
    text = render_credits(report)
    assert detail in text and "4 settled credits" in text
    assert "credits per recovery" not in text


def test_a_crash_before_an_outcome_is_recorded_withholds_the_ratio() -> None:
    report = CreditStatus(
        enabled=True,
        month="2026-11",
        cap=10,
        calls=2,
        recovered=1,
        measured_calls=1,
        measured_credits=1,
        used=1,
        reserved=1,
        uncertain=1,
    )
    text = render_credits(report)
    assert "1 of 1 tracked reads recovered" in text and "credits per recovery" not in text
    assert "1 ledger entry without a recorded outcome" in text
