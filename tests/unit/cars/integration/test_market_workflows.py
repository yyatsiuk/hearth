"""Fair price obtains bounded comparable searches and binds fallback rows exactly."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, ReadTarget, Ref, Row
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.service import research


@pytest.fixture(autouse=True)
def _no_real_publisher_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second read of one host waits 3 s (cars/scheduler.py). These tests check which
    rows are kept."""
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0.0)


_EVALS = Path(__file__).resolve().parents[4] / "evals" / "cars"
_NOW = datetime(2026, 11, 25, 21, tzinfo=UTC)
_VIN = "000TEST02KX000371"
_TRUECAR = f"https://www.truecar.com/used-cars-for-sale/listing/{_VIN}/2020-toyota-camry/"


@pytest.mark.parametrize("count", (5, 4))
async def test_replay_fair_lifecycle(count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(_EVALS))
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    from fair_market_replay import replay, score  # noqa: PLC0415 - evaluator script path

    query, report = await replay(count)
    assert score(query, report, count) == []


async def test_refused_detail_uses_already_read_same_publisher_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    query = CarQuery(kind="value", topic="fair", urls=(_TRUECAR,), zip="98101", radius_mi=50)
    families = tuple(p for p in require_providers() if p.key == "truecar")
    calls: list[ReadTarget] = []

    async def read(target: ReadTarget) -> Document:
        calls.append(target)
        if target.url == _TRUECAR:
            return Document(
                url=target.url,
                final_url=target.url,
                status="blocked",
                http_status=403,
                fetched_at=_NOW,
            )
        ref = Ref(source=target.source, url=target.url, read_at=_NOW, locator="Exact VIN card")
        found = Row(
            key=f"truecar/{_VIN}",
            kind="listing",
            refs=(ref,),
            claims=(
                Claim(field="vin", value=_VIN, unit=None, refs=(ref,)),
                Claim(field="listing_url", value=_TRUECAR, unit=None, refs=(ref,)),
                Claim(field="ask_usd", value=20500, unit="USD", refs=(ref,)),
            ),
        )
        return InventoryDocument(
            url=target.url,
            final_url=target.url,
            status="ok",
            fetched_at=_NOW,
            markdown="# Used Toyota Camry",
            inventory=(found,),
        )

    report = await research(query, read, families=families)
    assert [call.role for call in calls] == ["inventory", "subject"]
    assert [(c.source, c.status) for c in report.coverage[:2]] == [
        ("truecar", "partial"),
        ("truecar", "refused"),
    ]
    (subject,) = report.rows
    assert all(ref.url != _TRUECAR for ref in subject.refs)
    assert [(c.value, c.refs[0].url) for c in subject.claims if c.field == "ask_usd"] == [
        (20500, calls[0].url)
    ]
    assert report.message == "Missing subject fields · make, model, model year, exact mileage."


async def test_compare_vin_selectors_share_one_exact_inventory_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(_EVALS))
    from methodology import MarketFixture, synthetic_vin  # noqa: PLC0415 - evaluator script path

    from hearth.offers.cars.analysis.presentation import render_market  # noqa: PLC0415 - exercise reply

    first, second = synthetic_vin(101), synthetic_vin(102)
    query = CarQuery(
        kind="compare",
        vin=first,
        make="Toyota",
        model="Camry",
        years=(2018, 2020),
        zip="98101",
        radius_mi=50,
    )
    calls: list[str] = []
    families = tuple(p for p in require_providers() if p.key == "truecar")

    async def read(target: ReadTarget) -> Document:
        calls.append(target.url)
        fixture = MarketFixture(_TRUECAR, target.url, _NOW)
        return InventoryDocument(
            url=target.url,
            final_url=target.url,
            status="ok",
            fetched_at=_NOW,
            markdown="# Used Toyota Camry",
            inventory=(fixture.row("second", second, 20000), fixture.row("first", first, 22800)),
        )

    report = await research(query, read, families=families, vin_selectors=(first, second))
    assert len(calls) == len(set(calls)) == 2
    assert [row.key for row in report.rows] == [f"vin/{first}", f"vin/{second}"]
    reply = render_market(report, query)
    assert "| Price | $22,800 [1,2] ask" in reply
    market = next(line for line in reply.splitlines() if line.startswith("| Market position"))
    assert market.count("Not enough comparables (0)") == 2


async def test_comparable_selection_widens_radius_and_discloses_unknown_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(_EVALS))
    from fair_market_replay import replay  # noqa: PLC0415 - evaluator script path

    query, report = await replay(5, wide=True)
    data = {claim.field: claim.value for claim in report.rows[0].claims}
    assert data["market_tier"] == "tier 2 (100 mi, year ±1)"
    assert data["unique_vehicles"] == 5
    assert "title not stated for 1" in str(data["market_notes"])
    assert "trim not matched" in str(data["market_notes"])
    assert query.radius_mi == 50
