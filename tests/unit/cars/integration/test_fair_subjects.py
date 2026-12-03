"""The fair workflow resolves named offers and caller inputs against one public sample."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from math import exp
from urllib.parse import parse_qs, urlsplit

import pytest
from tests.support.reply_service import installed_replies

from hearth.daemon import replies
from hearth.daemon.tool_support import current
from hearth.mcp.server import server
from hearth.models import Document
from hearth.offers.cars.analysis.evidence import numeric
from hearth.offers.cars.contracts import CarQuery, Claim, Provider, ReadTarget, Ref, Row
from hearth.offers.cars.fair_service import research_fair
from hearth.offers.cars.history.observations import Observation
from hearth.offers.cars.history.subject import history_subject
from hearth.offers.cars.market_reads import _MarketReads
from hearth.offers.cars.marketplaces.structured import InventoryDocument
from hearth.offers.cars.registry import require_providers
from hearth.offers.cars.render import render
from hearth.offers.cars.scheduler import _Queue
from hearth.offers.cars.service import research
from hearth.tools.registration import ToolResult
from hearth.tools.reply import ReplyCall


@pytest.fixture(autouse=True)
def _no_real_publisher_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second read of one host waits 3 s (cars/scheduler.py). These tests check the fair
    price, not that gap."""
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0.0)
    monkeypatch.setattr("hearth.daemon.offer_reads._SPACING_S", 0.0)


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
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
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


async def test_history_uses_the_exact_remembered_inventory_card(public_inventory) -> None:
    read = _reader(public_inventory)
    query = CarQuery(kind="listings", make="Honda", model="Civic", zip="90001", urls=(_INDEX,))
    await research(query, read, families=_families())
    history = CarQuery(kind="history", urls=(_PARTNER,))
    report = await research(history, read, families=_families())
    assert "2021 Honda Civic" in render(report, history)
    assert "Model-year checks need a verified year" not in render(report, history)


async def test_seeded_vin_with_odometer_and_no_ask_still_gets_an_estimate(public_inventory) -> None:
    read = _reader(public_inventory)
    base = _card("autotrader", _AUTO, 37, link=_AUTO, asks=())
    subject = base.model_copy(
        update={
            "claims": (
                *base.claims,
                Claim(
                    field="vin",
                    value="000TEST023X000341",
                    unit=None,
                    refs=base.refs,
                ),
            )
        }
    )
    q = CarQuery(kind="value", topic="fair", vin="000TEST023X000341", zip="90001")
    reads = _MarketReads(
        read,
        _Queue(deadline=asyncio.get_running_loop().time() + 5),
        {p.key: p for p in _families()},
    )
    report = await research_fair(q, reads, subject=subject)
    assert report.message == "Missing subject fields · asking price."
    assert numeric(report.rows[0], "market_expected_usd", "USD") is not None
    assert numeric(report.rows[0], "difference_pct", "percent") is None


async def test_value_search_fits_read_without_shopper_bounds(public_inventory, monkeypatch) -> None:
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    rows, seen = public_inventory
    displayed = rows[4]

    async def read(target: ReadTarget) -> Document:
        seen.append(target)
        params = parse_qs(urlsplit(target.url).query)
        narrow = "maxprice" in params
        return InventoryDocument(
            url=target.url,
            final_url=target.url,
            status="ok",
            fetched_at=_NOW,
            markdown="Used Honda Civics",
            inventory=(displayed,) if narrow else rows,
        )

    q = CarQuery(
        kind="listings",
        make="Honda",
        model="Civic",
        zip="90001",
        radius_mi=50,
        years=(2019, 2022),
        price_usd=(None, 25000),
        miles=(20000, 40000),
        sort="value",
    )
    report = await research(q, read, families=_families()[:1])
    reads = [parse_qs(urlsplit(t.url).query) for t in seen]
    assert len(reads) == 2
    assert {key: reads[1][key] for key in ("minyear", "maxyear", "radius")} == {
        "minyear": ["2016"],
        "maxyear": ["2025"],
        "radius": ["200"],
    }
    assert not reads[1].keys() & {"maxprice", "minmiles", "maxmiles"}
    assert report.rows and "distinct cars" in render(report, q)
    assert all(20000 <= numeric(r, "miles", "mi") <= 40000 for r in report.rows)


async def test_combined_check_uses_the_card_seen_by_history(public_inventory, monkeypatch) -> None:
    installed_replies(monkeypatch)
    run = replies._run

    async def with_engine(name: str, call: ReplyCall) -> ToolResult:
        current.get().reads.service.engine = object()  # type: ignore[assignment]
        return await run(name, call)

    monkeypatch.setattr(replies, "_run", with_engine)
    read = _reader(public_inventory)
    q = CarQuery(kind="listings", make="Honda", model="Civic", zip="90001", urls=(_INDEX,))
    await research(q, read, families=_families())

    async def split_reader(target: ReadTarget) -> Document:
        # The remembered public page is only accessible to the first part that reads it.
        if target.url == _INDEX and any(t.url == _INDEX for t in public_inventory[1]):
            return Document(
                url=target.url, final_url=target.url, status="not_found", fetched_at=_NOW
            )
        return await read(target)

    public_inventory[1].clear()
    monkeypatch.setattr("hearth.daemon.offer_cars.PublicReader", lambda *a, **kw: split_reader)
    monkeypatch.setattr("hearth.daemon.offer_cars.require_providers", _families)
    monkeypatch.setattr("hearth.daemon.offer_reads._SPACING_S", 0)
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    result = await server.call_tool(
        "offers", {"kind": "car_check", "urls": [_PARTNER], "destination": "90001"}
    )
    reply = result.content[0].text
    assert "$16,000" in reply and "expected" in reply
    assert "Missing subject fields" not in reply
    assert "Supplied page did not establish" not in reply
    assert sum(t.url == _INDEX for t in public_inventory[1]) == 1


async def test_compare_can_use_a_card_for_a_short_truecar_address(public_inventory, monkeypatch):
    monkeypatch.setattr("hearth.offers.cars.scheduler._SPACING_S", 0)
    vin = "000TEST023X000341"
    short = f"https://www.truecar.com/used-cars-for-sale/listing/{vin}/"
    actual = short + "2021-honda-civic/"
    rows, calls = public_inventory
    card = _card("autotempest", _INDEX, 41, link=actual, asks=(16400,), origin="truecar")
    family = tuple(p for p in require_providers() if p.key in {"truecar", "autotempest"})

    async def read(target: ReadTarget) -> Document:
        calls.append(target)
        if target.url == _INDEX:
            return InventoryDocument(
                url=target.url,
                final_url=target.url,
                status="ok",
                fetched_at=_NOW,
                markdown="# Used Honda Civics",
                inventory=(*rows, card),
            )
        return Document(url=target.url, final_url=target.url, status="not_found", fetched_at=_NOW)

    await research(
        CarQuery(kind="listings", make="Honda", model="Civic", urls=(_INDEX,)),
        read,
        families=family,
    )
    q = CarQuery(kind="compare", urls=(short, _PARTNER))
    report = await research(q, read, families=family)
    assert len(report.rows) == 2
    assert "$16,400" in render(report, q)


def test_live_vin_quote_is_preferred_over_an_incomplete_inventory_card() -> None:
    card = _card("autotrader", _AUTO, 5, link=_AUTO, asks=())
    observed = Observation(
        ref=card.refs[0],
        live_listing=True,
        model_year=2020,
        trim="LX",
        miles=41000,
        price=Decimal("15500"),
        price_kind="ask",
    )
    result = history_subject(card, (card,), (observed,))
    assert result is not None
    assert numeric(result, "ask_usd", "USD") == 15500
    assert numeric(result, "miles", "mi") == 41000
