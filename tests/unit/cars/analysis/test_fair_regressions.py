from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hearth.offers.cars.analysis import analyze
from hearth.offers.cars.contracts import Batch, CarQuery

_DETAIL = "https://www.autotrader.com/cars-for-sale/vehicle/800000101"
_INDEX = "https://www.truecar.com/inventory/"
_ROOT = Path(__file__).resolve().parents[4] / "evals" / "cars"


@pytest.mark.parametrize("scenario", ("too far apart", "unknown condition", "conflicting bound"))
def test_fair_verdict_requires_compatible_observations(
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    monkeypatch.syspath_prepend(str(_ROOT))
    from methodology import MarketFixture, synthetic_vin  # noqa: PLC0415 - eval script path

    now = datetime(2026, 11, 26, tzinfo=UTC)
    fixture = MarketFixture(_DETAIL, _INDEX, now)
    original = fixture.positive()
    q = CarQuery(
        kind="value",
        topic="fair",
        urls=(_DETAIL, _INDEX),
        zip="98101",
        radius_mi=50,
        price_usd=(None, 25000),
    )
    if scenario == "too far apart":
        rows = (
            original[0],
            fixture.row("early", synthetic_vin(1), 19000, age=timedelta(hours=23)),
            fixture.row("late", synthetic_vin(2), 20000, age=-timedelta(hours=23)),
            *original[3:6],
        )
    elif scenario == "unknown condition":
        unknown = {"condition": "Unknown", "title_label": "Unknown"}
        rows = (
            fixture.row("subject", "4T1B11HK6KUZZ0001", 22807, subject=True, extra=unknown),
            *(
                fixture.row(f"unknown-{i}", synthetic_vin(i), 19000 + 1000 * i, extra=unknown)
                for i in range(5)
            ),
        )
    else:
        rows = (*original, fixture.row("conflict", synthetic_vin(2), 30000))
    result = analyze(q, (Batch(rows=rows, coverage=()),))
    assert not any(c.field == "sample_median_usd" for r in result.rows for c in r.claims)
    assert "Insufficient evidence" in [
        c.value for c in result.rows[0].claims if c.field == "verdict"
    ]
