"""The fair workflow resolves named offers and caller inputs against one public sample."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from math import exp

import pytest

from hearth.cars.analysis.evidence import numeric
from hearth.cars.contracts import CarQuery, Claim, Provider, ReadTarget, Ref, Row
from hearth.cars.marketplaces.structured import InventoryDocument
from hearth.cars.registry import require_providers
from hearth.cars.render import render
from hearth.cars.service import research
from hearth.models import Document

_INDEX = (
    "https://www.autotempest.com/results?"
    "make=honda&model=civic&zip=90001&radius=50&minyear=2019&maxyear=2022"
)
_AUTO = "https://www.autotrader.com/cars-for-sale/vehicle/123456789"
_PARTNER = "https://www.cargurus.com/Cars/listing/123456789"
_NOW = datetime(2026, 11, 25, 20, tzinfo=UTC)


def _card(
    source: str,
    url: str,
    index: int,
    *,
    link: str,
    asks: tuple[int, ...],
    origin: str | None = None,
    complete: bool = True,
) -> Row:
    ref = Ref(source=source, url=url, read_at=_NOW, locator=f"Civic card {index}")
    values = [
        ("make", "Honda", None),
        ("model", "Civic", None),
        ("year", 2019 + index % 4, None),
        ("trim", "LX", None),
        ("location", "Los Angeles, CA", None),
        ("condition", "used", None),
        ("auction_state", "active", None),
        ("origin_zip", "90001", None),
        ("distance_mi", 10, "mi"),
        ("listing_url", link, None),
    ]
    if complete:
        values.append(("miles", 20117 + index * 2231, "mi"))
    if origin:
        values.append(("origin_platform", origin, None))
    return Row(
        key=f"{source}/{index}",
        kind="listing",
        refs=(ref,),
        claims=(
            *(
                Claim.model_validate({"field": field, "value": value, "unit": unit, "refs": (ref,)})
                for field, value, unit in values
            ),
            *(Claim(field="ask_usd", value=ask, unit="USD", refs=(ref,)) for ask in asks),
        ),
    )


@pytest.fixture
def public_inventory() -> tuple[tuple[Row, ...], list[ReadTarget]]:
    peers = tuple(
        _card(
            "autotempest",
            _INDEX,
            i,
            link=f"https://www.cargurus.com/Cars/listing/{100000000 + i}",
            asks=(round(28000 * exp(-0.04 * (20117 + i * 2231) / 10000 - 0.08 * (i % 4))),),
            origin="cargurus",
        )
        for i in range(36)
    )
    return (
        *peers,
        _card("autotempest", _INDEX, 37, link=_AUTO, asks=(14079,), origin="autotrader"),
        _card("autotempest", _INDEX, 38, link=_PARTNER, asks=(16000,), origin="cargurus"),
    ), []


def _families() -> tuple[Provider, ...]:
    return tuple(p for p in require_providers() if p.key in {"autotempest", "autotrader"})


def _reader(
    public_inventory: tuple[tuple[Row, ...], list[ReadTarget]],
) -> Callable[[ReadTarget], Awaitable[Document]]:
    rows, calls = public_inventory

    async def read(target: ReadTarget) -> Document:
        calls.append(target)
        observed = (
            (_card("autotrader", _AUTO, 37, link=_AUTO, asks=(), complete=False),)
            if target.url == _AUTO
            else rows
        )
        # An inventory quote can expose two published asks on a subsequent observation.
        if len(calls) > 1 and target.url == _INDEX:
            observed = tuple(
                r.model_copy(
                    update={
                        "claims": (
                            *r.claims,
                            Claim(field="ask_usd", value=14164, unit="USD", refs=r.refs),
                        )
                    }
                )
                if r.key == "autotempest/37"
                else r
                for r in observed
            )
        return InventoryDocument(
            url=target.url,
            final_url=target.url,
            status="ok",
            fetched_at=_NOW,
            markdown="# Used Honda Civics",
            inventory=observed,
        )

    return read


@pytest.mark.parametrize(("url", "ask"), [(_AUTO, 14079), (_PARTNER, 16000)])
async def test_uses_inventory_from_prior_search_for_the_exact_subject(
    public_inventory: tuple[tuple[Row, ...], list[ReadTarget]], url: str, ask: int
) -> None:
    read = _reader(public_inventory)
    q = CarQuery(
        kind="listings",
        make="Honda",
        model="Civic",
        zip="90001",
        radius_mi=50,
        years=(2019, 2022),
        urls=(_INDEX,),
    )
    await research(q, read, families=_families())
    public_inventory[1].clear()
    fair = CarQuery(kind="value", topic="fair", urls=(url,), zip="90001", radius_mi=50)
    report = await research(fair, read, families=_families())
    subject = report.rows[0]
    assert numeric(subject, "subject_ask_usd", "USD") == ask
    if url == _AUTO:
        assert {c.value for c in subject.claims if c.field == "ask_usd"} == {14079, 14164}
    assert numeric(subject, "market_expected_usd", "USD") is not None
    assert all(target.url != _PARTNER for target in public_inventory[1])
    assert (public_inventory[1][0].url == _AUTO) is (url == _AUTO)


@pytest.mark.parametrize("miles", [(42000, 42000), None])
async def test_attribute_subject_quotes_or_names_the_missing_field(
    public_inventory: tuple[tuple[Row, ...], list[ReadTarget]], miles: tuple[int, int] | None
) -> None:
    q = CarQuery(
        kind="value",
        topic="fair",
        make="Honda",
        model="Civic",
        zip="90001",
        radius_mi=50,
        years=(2020, 2020),
        miles=miles,
        price_usd=(18000, 18000),
    )
    answer = render(await research(q, _reader(public_inventory), families=_families()), q)
    if miles is None:
        assert answer == "Missing subject fields · exact mileage."
    else:
        assert "Expected ask" in answer
        assert "Caller-supplied" in answer
        assert "Insufficient evidence" not in answer


async def test_inventory_address_names_the_number_of_cars(
    public_inventory: tuple[tuple[Row, ...], list[ReadTarget]],
) -> None:
    q = CarQuery(kind="value", topic="fair", urls=(_INDEX,), zip="90001")
    reply = render(await research(q, _reader(public_inventory), families=_families()), q)
    assert (
        reply == "This address is a search page with 38 cars. "
        "A verdict needs one listing, a VIN or attributes."
    )
    assert len(public_inventory[1]) == 1


async def test_compare_resolves_a_remembered_aggregator_address_like_check(
    public_inventory: tuple[tuple[Row, ...], list[ReadTarget]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hearth.cars.service._SPACING_S", 0)
    remembered = _reader(public_inventory)

    async def read(target: ReadTarget) -> Document:
        if target.url in {_INDEX, _AUTO}:
            return await remembered(target)
        # Wider comparable searches are other pages; here they list no further cars.
        public_inventory[1].append(target)
        return InventoryDocument(
            url=target.url, final_url=target.url, status="ok", fetched_at=_NOW, inventory=()
        )

    search = CarQuery(
        kind="listings",
        make="Honda",
        model="Civic",
        zip="90001",
        radius_mi=50,
        years=(2019, 2022),
        urls=(_INDEX,),
    )
    await research(search, read, families=_families())
    public_inventory[1].clear()
    q = CarQuery(kind="compare", urls=(_AUTO, _PARTNER), zip="90001", radius_mi=50)
    report = await research(q, read, families=_families())
    assert len(report.rows) == 2
    partner = next(row for row in report.rows if row.key == "autotempest/38")
    assert {c.value for c in partner.claims if c.field == "ask_usd"} == {16000}
    assert all(target.url != _PARTNER for target in public_inventory[1])
    assert "$16,000" in render(report, q)
