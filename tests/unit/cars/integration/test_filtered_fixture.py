"""A synthetic inventory address must never stand for a differently scoped capture."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.registry import providers

_EVALS = Path(__file__).resolve().parents[4] / "evals" / "cars"


async def test_filtered_replay_binding_is_exclusive_to_the_synthetic_panel_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(_EVALS))
    from panel import Probe  # noqa: PLC0415 - evaluator script path
    from replay import ReplayReader  # noqa: PLC0415 - evaluator script path

    original = "https://www.carmax.com/cars/toyota/camry"
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    probe = Probe(
        id="carmax",
        requested=original,
        landed=original,
        at=stamp,
        status="ok",
        usability="inventory",
    )
    q = CarQuery(
        kind="listings",
        market="used",
        make="Toyota",
        model="Camry",
        years=(2019, 2022),
        zip="98101",
        radius_mi=50,
        price_usd=(10000, 25000),
        miles=(25000, 80000),
    )
    carmax = next(p for p in providers() if p.key == "carmax")
    (target,) = carmax.targets(q)
    synthetic = ReplayReader({"carmax": probe}, None)
    synthetic.query = q
    doc = await synthetic(target)
    assert doc.ok and doc.final_url == target.url and doc.url != original

    synthetic.query = q.model_copy(update={"zip": "90001"})
    assert not (await synthetic(target)).ok
    synthetic.query = q
    changed = target.model_copy(update={"url": target.url.replace("price=25000", "price=30000")})
    assert not (await synthetic(changed)).ok

    capture = Document(
        url=original, final_url=original, fetched_at=stamp, status="ok", markdown="original"
    )
    (tmp_path / "carmax.json").write_text(capture.model_dump_json(), encoding="utf-8")
    captured = ReplayReader({"carmax": probe}, tmp_path)
    captured.query = q
    assert not (await captured(target)).ok
    assert (await captured(ReadTarget(source="carmax", url=original, role="inventory"))) == capture
