"""A publisher that refuses every automated read is not asked for a day, across restarts."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from hearth.config import Settings
from hearth.daemon.offer_reads import PublicReads
from hearth.daemon.offer_refusal_horizon import RefusalHorizon
from hearth.daemon.tool_support import current
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget, Report
from hearth.offers.cars.marketplaces.summary import source_lines
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.source_reads import _result
from hearth.policy.gate import PolicyGate

_URL = "https://www.carmax.com/cars/toyota/camry?location=seattle+wa"
_KEYS = ("carmax.com", "carmax")
_NOW = datetime(2026, 11, 26, 18, tzinfo=UTC)


def test_three_refusals_in_a_row_hold_the_publisher_for_a_day(tmp_path: Path) -> None:
    store = tmp_path / "car-refusals.json"
    horizon = RefusalHorizon(store)
    for _ in range(2):
        horizon.record(_KEYS, refused=True, now=_NOW)
    horizon.record(_KEYS, refused=False, now=_NOW)  # a success starts the count over
    for _ in range(2):
        horizon.record(_KEYS, refused=True, now=_NOW)
    assert horizon.until(_KEYS, _NOW) is None
    horizon.record(_KEYS, refused=True, now=_NOW)
    restarted = RefusalHorizon(store)  # a new daemon reads the same record
    assert restarted.until(_KEYS, _NOW) == _NOW + timedelta(hours=24)
    assert restarted.until(("carmax",), _NOW + timedelta(hours=24)) is None
    assert restarted.until(("truecar.com", "truecar"), _NOW) is None
    store.write_text("not json", encoding="utf-8")
    assert RefusalHorizon(store).until(_KEYS, _NOW) is None


async def test_a_held_publisher_is_not_asked_and_its_source_line_says_until_when(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("hearth.daemon.offer_refusals._TTL_S", 0)  # the ten-minute memory
    asked: list[str] = []

    async def refuse(target: ReadTarget) -> Document:
        asked.append(target.url)
        return Document(
            url=target.url,
            final_url=target.url,
            status="blocked",
            http_status=403,
            fetched_at=datetime.now(UTC),
        )

    def daemon() -> SimpleNamespace:
        return SimpleNamespace(
            reads=SimpleNamespace(service=SimpleNamespace(gate=PolicyGate(Settings())))
        )

    target = ReadTarget(source="carmax", url=_URL, role="inventory")
    token = current.set(daemon())  # type: ignore[arg-type]
    try:
        for _ in range(3):
            await PublicReads().read(refuse, target)
    finally:
        current.reset(token)
    # A restarted daemon: a new gate and a new memory, with the same hearth home.
    token = current.set(daemon())  # type: ignore[arg-type]
    try:
        held = await PublicReads().read(refuse, target)
    finally:
        current.reset(token)
    assert len(asked) == 3
    q = CarQuery(kind="listings", make="Toyota", model="Camry", zip="98101")
    provider = next(p for p in require_providers() if p.key == "carmax")
    (coverage,) = _result(q, provider, target, held).coverage
    assert coverage.status == "refused"
    report = Report(rows=(), coverage=(coverage,), eligible=0, shown=0, excluded=(), sources=())
    (line,) = source_lines(report)
    assert line.startswith("Refused · CarMax refuses automated reads; not asked until 20")
    assert line.count("not asked") == 1
