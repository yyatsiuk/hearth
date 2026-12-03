"""The listings reply: a capped limit, and one line that sums up the market it found."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tests.support.reply_service import installed_replies

from hearth.daemon import offer_cars, replies
from hearth.daemon.offer_car_plan import Part
from hearth.daemon.offer_cars import Reader
from hearth.daemon.reply_protocol import ReplyCall
from hearth.daemon.tool_registry import ToolResult
from hearth.daemon.tool_support import current
from hearth.mcp.server import server
from hearth.offers.cars.analysis.ask_summary import ask_summary
from hearth.offers.cars.contracts import Claim, Provider, Ref, Report, Row

_READ = datetime(2026, 11, 26, tzinfo=UTC)


def _listing(number: int, ask: int, trim: str | None) -> Row:
    url = f"https://www.autotrader.com/cars-for-sale/vehicle/{100000 + number}"
    ref = Ref(source="autotrader", url=url, read_at=_READ, locator=f"Listing {number}")
    fields: dict[str, object] = {
        "year": 2021,
        "make": "Tesla",
        "model": "Model 3",
        "trim": trim,
        "listing_url": url,
        "miles": 30000 + number,
    }
    claims = [
        Claim(field=k, value=v, unit="mi" if k == "miles" else None, refs=(ref,))
        for k, v in fields.items()
        if v is not None
    ]
    claims.append(Claim(field="ask_usd", value=Decimal(ask), unit="USD", refs=(ref,)))
    return Row(key=f"autotrader/{number}", kind="listing", refs=(ref,), claims=tuple(claims))


def _fixture(monkeypatch: pytest.MonkeyPatch, rows: tuple[Row, ...]) -> list[int]:
    installed_replies(monkeypatch)
    run = replies._run
    limits: list[int] = []

    async def with_fixture_engine(name: str, call: ReplyCall) -> ToolResult:
        current.get().reads.service.engine = None  # type: ignore[assignment] - stubbed reader
        return await run(name, call)

    async def read(part: Part, reader: Reader, providers: tuple[Provider, ...]) -> Report:
        assert part.query.kind == "listings"
        limits.append(part.query.limit)
        return Report(
            rows=rows,
            coverage=(),
            eligible=len(rows),
            shown=min(part.query.limit, len(rows)),
            excluded=(),
            sources=tuple(row.refs[0] for row in rows),
        )

    monkeypatch.setattr(replies, "_run", with_fixture_engine)
    monkeypatch.setattr(offer_cars, "read_part", read)
    return limits


async def test_a_limit_above_the_cap_is_capped_and_the_header_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = tuple(_listing(n, 20000 + 100 * n, "Long Range") for n in range(25))
    limits = _fixture(monkeypatch, rows)
    arguments = {"kind": "car_sale", "make": "Tesla", "model": "Model 3", "limit": 40}
    result = await server.call_tool("offers", arguments)
    header = result.content[0].text.splitlines()[0]
    assert limits == [20]
    assert header.startswith("Showing 20 of 25")
    assert "limit capped at 20" in header


def _with(row: Row, field: str, value: object, unit: str | None = None) -> Row:
    claim = Claim(field=field, value=value, unit=unit, refs=row.refs)
    return row.model_copy(update={"claims": (*row.claims, claim)})


def test_asks_in_bounds_count_each_car_once_with_quartiles_and_trims() -> None:
    cars = (
        _listing(1, 17995, "Standard Range Plus"),
        _listing(2, 19120, "Long Range"),
        _listing(3, 20000, "Standard Range Plus"),
        _listing(4, 21400, None),
        _listing(5, 21300, "Performance"),
        _listing(6, 22800, "Long Range"),
        _with(_listing(7, 15000, "Long Range"), "unchecked_bound", "distance"),
    )
    assert ask_summary(cars) == (
        "Asks in bounds · 6 cars · median $20,650 · middle half $19,340 to $21,375"
        " · from $17,995 · by trim: Standard Range Plus 2 from $17,995"
        " · Long Range 2 from $19,120 · Performance 1 from $21,300 · no trim 1"
    )
    joined = _with(_listing(8, 18000, "Long Range"), "ask_usd", Decimal(17500), "USD")
    few = (joined, _listing(9, 19000, None), _listing(10, 20000, None), cars[-1])
    assert ask_summary(few) == "Asks in bounds · 3 cars · from $17,500"
    assert ask_summary((cars[-1],)) is None


def test_trim_counts_add_up_to_the_cars_in_bounds() -> None:
    # 2026-11-26: an agent read the top five trims (57 cars) against 75 as a discrepancy.
    trims = ("LE", "SE", "XLE", "XSE", "TRD", "Hybrid LE", "Nightshade")
    cars = tuple(_listing(n, 20000 + n, trims[n % 7] if n < 20 else None) for n in range(23))
    line = ask_summary(cars)
    assert line is not None
    groups = line.split(" · by trim: ")[1].split(" · ")
    assert groups[-2:] == ["other trims 5", "no trim 3"]
    assert sum(int(part.split()[-3 if " from " in part else -1]) for part in groups) == 23


async def test_the_listings_reply_carries_the_summary_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = tuple(_listing(n, 20000 + 100 * n, "Long Range") for n in range(6))
    _fixture(monkeypatch, rows)
    arguments = {"kind": "car_sale", "make": "Tesla", "model": "Model 3"}
    text = (await server.call_tool("offers", arguments)).content[0].text
    assert "Asks in bounds · 6 cars · median $20,250 · middle half $20,125 to $20,375" in text


async def test_model_value_median_reads_the_car_sale_sample_and_sums_it_by_year(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    run = replies._run
    asked: list[tuple[str, str]] = []

    async def with_fixture_engine(name: str, call: ReplyCall) -> ToolResult:
        current.get().reads.service.engine = None  # type: ignore[assignment] - stubbed reader
        return await run(name, call)

    async def read(part: Part, reader: Reader, providers: tuple[Provider, ...]) -> Report:
        asked.append((part.query.kind, str(part.query.zip)))
        rows = (
            ()
            if part.query.kind == "value"
            else tuple(_listing(n, 20000 + 100 * n, None) for n in range(6))
        )
        if part.query.kind == "listings":
            rows = tuple(_with_year(row, 2020 + n % 2) for n, row in enumerate(rows))
        return Report(
            rows=rows, coverage=(), eligible=len(rows), shown=len(rows), excluded=(), sources=()
        )

    monkeypatch.setattr(replies, "_run", with_fixture_engine)
    monkeypatch.setattr(offer_cars, "read_part", read)
    arguments = {
        "kind": "car_model",
        "make": "Tesla",
        "model": "Model 3",
        "years": [2020, 2021],
        "topic": "value",
        "destination": "94103",
    }
    text = (await server.call_tool("offers", arguments)).content[0].text
    assert sorted(asked) == [("listings", "94103"), ("value", "94103")]
    median = text[text.index("Median asking price") :]
    assert "Asks in bounds · 6 cars · median $20,250" in median
    assert "by year: 2020 3 from $20,000 · 2021 3 from $20,100" in median
    assert "0 source reads" not in median


def _with_year(row: Row, year: int) -> Row:
    claims = tuple(
        claim.model_copy(update={"value": year}) if claim.field == "year" else claim
        for claim in row.claims
    )
    return row.model_copy(update={"claims": claims})
