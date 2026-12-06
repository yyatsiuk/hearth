"""Public offers routing over the installed MCP reply path."""

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies
from typer.testing import CliRunner

from hearth.cli import app
from hearth.daemon import offer_cars, replies
from hearth.daemon.offer_car_plan import Part, plan
from hearth.daemon.offer_cars import Reader
from hearth.daemon.tool_support import current
from hearth.mcp.server import server
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Claim, Provider, ReadTarget, Ref, Report, Row
from hearth.offers.cars.history.display import HistoryReport
from hearth.tools.registration import ToolResult
from hearth.tools.reply import ReplyCall

_LISTING = "https://www.autotrader.com/cars-for-sale/vehicle/100001"
_SECOND = "https://www.autotrader.com/cars-for-sale/vehicle/100002"
_VIN = "000TEST023X000341"


async def test_topic_error_lists_the_methods_for_the_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    with pytest.raises(ToolError) as error:
        await server.call_tool("offers", {"kind": "car_check", "topic": "complaints"})
    assert str(error.value) == "car_check topics: price, history, recalls, specs, reports."


async def test_catalog_distinguishes_rental_from_sale(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    offers = next(t for t in await server.list_tools() if t.name == "offers")
    fields = offers.input_schema["properties"]
    assert fields["kind"]["enum"] == [
        "flight",
        "calendar",
        "hotel",
        "rental",
        "car_rental",
        "train",
        "car_sale",
        "car_check",
        "car_compare",
        "car_model",
        "home_rent",
        "home_sale",
        "home_check",
        "product",
        "job",
    ]
    assert "radius_mi" in fields
    assert "car_check" in fields["topic"]["description"]
    assert "car_model" in fields["topic"]["description"]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"kind": "car_sale", "destination": "Seattle, WA", "radius_mi": 50}, [("listings", None)]),
        ({"kind": "car_compare", "urls": [_LISTING, _SECOND]}, [("compare", None)]),
        ({"kind": "car_check", "vin": _VIN, "topic": "price"}, [("value", "fair")]),
        ({"kind": "car_check", "urls": [_LISTING], "topic": "history"}, [("history", None)]),
        ({"kind": "car_check", "urls": [_LISTING], "topic": "recalls"}, [("facts", "recalls")]),
        (
            {"kind": "car_check", "vin": _VIN, "topic": "specs"},
            [("facts", "decode"), ("facts", "safety"), ("facts", "economy")],
        ),
        ({"kind": "car_check", "vin": _VIN, "topic": "reports"}, [("history", "reports")]),
        (
            {"kind": "car_model", "make": "Toyota", "model": "Camry", "topic": "value"},
            [("value", "guide"), ("listings", None)],
        ),
        (
            {
                "kind": "car_model",
                "make": "Toyota",
                "model": "Camry",
                "years": [2022, 2022],
                "topic": "recalls",
            },
            [("facts", "recalls")],
        ),
        (
            {
                "kind": "car_model",
                "make": "Ford",
                "model": "Focus",
                "years": [2009, 2018],
                "topic": "problems",
            },
            [("facts", "problems")],
        ),
        (
            {
                "kind": "car_model",
                "make": "Honda",
                "model": "CR-V",
                "years": [2023, 2023],
                "topic": "cost",
            },
            [("value", "ownership_cost")],
        ),
    ],
)
def test_new_kinds_select_existing_queries(
    arguments: dict[str, Any], expected: list[tuple[str, str | None]]
) -> None:
    parts = plan(arguments)
    assert [(p.query.kind, p.query.topic) for p in parts] == expected
    if arguments["kind"] == "car_sale":
        assert (parts[0].query.zip, parts[0].query.radius_mi, parts[0].query.limit) == (
            "98101",
            50,
            10,
        )


def test_attributes_only_quote_is_an_asking_price_not_a_search_ceiling() -> None:
    arguments = {
        "kind": "car_check",
        "make": "Toyota",
        "model": "Camry",
        "years": [2020, 2020],
        "miles": [40_000, 40_000],
        "max_price": 18_000,
    }
    price, history = plan(arguments)
    assert price.query.topic == "fair"
    assert price.query.price_usd == (18_000, 18_000)
    assert not price.query.urls and not price.query.vin
    assert history.query.kind == "history"
    with pytest.raises(ToolError, match="one year, mileage and max_price"):
        plan({**arguments, "miles": [30_000, 40_000]})


async def test_car_rental_and_old_aliases_share_the_same_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    fields = {"destination": "Paris", "start": "2027-02-12"}
    expected = await server.call_tool("availability", {"kind": "car", **fields})
    assert await server.call_tool("offers", {"kind": "car_rental", **fields}) == expected
    assert await server.call_tool("offers", {"kind": "car", **fields}) == expected


def _report(*fields: tuple[str, str | int | Decimal]) -> Report:
    source = Ref(
        source="autotrader",
        url=_LISTING,
        read_at=datetime(2026, 11, 25, tzinfo=UTC),
        locator="Synthetic vehicle",
    )
    claims = tuple(
        Claim(
            field=k,
            value=v,
            unit="USD" if k.endswith("_usd") else "percent" if k.endswith("_pct") else None,
            refs=(source,),
        )
        for k, v in fields
    )
    row = Row(key="vehicle", kind="record", refs=(source,), claims=claims)
    return Report(rows=(row,), coverage=(), eligible=1, shown=1, excluded=(), sources=(source,))


@pytest.mark.slow
async def test_check_keeps_finished_parts_in_order_when_history_stalls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    run = replies._run

    async def with_fixture_engine(name: str, call: ReplyCall) -> ToolResult:
        current.get().reads.service.engine = None  # type: ignore[assignment] - stubbed reader
        return await run(name, call)

    monkeypatch.setattr(replies, "_run", with_fixture_engine)
    entered: set[str] = set()
    all_started = asyncio.Event()
    cancelled = asyncio.Event()

    async def read(part: Part, reader: Reader, providers: tuple[Provider, ...]) -> Report:
        entered.add(part.name)
        if len(entered) == 2:
            all_started.set()
        await all_started.wait()
        if part.name == "History":
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return _report(
            ("year", 2022),
            ("make", "Toyota"),
            ("model", "Camry"),
            ("market_position", "Within the market range"),
            ("unique_vehicles", 6),
            ("red_flag", "Mileage conflict"),
            ("engine_l", Decimal("2.1234567890123456789")),
        )

    monkeypatch.setattr(offer_cars, "read_part", read)
    monkeypatch.setattr(offer_cars, "_CALL_DEADLINE_S", 0.25)
    result = await server.call_tool("offers", {"kind": "car_check", "urls": [_LISTING]})
    text = result.content[0].text
    expected = (
        "Identity",
        "Price position",
        "6 Camry comparables",
        "Mileage conflict",
        "History did not finish before the call deadline.",
        "Free sources",
        "Paid reports",
    )
    offsets = [text.index(item) for item in expected]
    assert offsets == sorted(offsets)
    assert len(text) <= 2500
    assert cancelled.is_set() and entered == {"Price", "History"}

    argv = ["offers", "car_check", "--url", _LISTING, "--json"]
    result = await asyncio.to_thread(CliRunner().invoke, app, argv)
    assert result.exit_code == 0
    report = json.loads(result.stdout, parse_float=Decimal)
    assert report["Price"]["rows"][0]["claims"][-1]["value"] == Decimal("2.1234567890123456789")
    assert report["History"] == {"error": "History did not finish before the call deadline."}


async def test_check_parts_share_publisher_refusals() -> None:
    pool = offer_cars._PublicReads()
    observed: list[str] = []

    async def refuse(target: ReadTarget) -> Document:
        observed.append(target.url)
        return Document(
            url=target.url,
            final_url=target.url,
            status="blocked",
            http_status=403,
            fetched_at=datetime(2026, 11, 25, tzinfo=UTC),
        )

    a = ReadTarget(source="autotrader", url=_LISTING, role="subject")
    b = ReadTarget(source="autotrader", url=_SECOND, role="record")
    first, second = await asyncio.gather(pool.read(refuse, a), pool.read(refuse, b))
    assert first.http_status == 403
    assert second.error == "Publisher already refused a read."
    assert observed == [_LISTING]


async def test_a_refusal_is_not_asked_again_on_the_next_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace  # noqa: PLC0415 - a stub daemon for the call context

    from hearth.config import Settings  # noqa: PLC0415
    from hearth.offers.cars.registry import require_providers  # noqa: PLC0415
    from hearth.offers.cars.source_reads import _result  # noqa: PLC0415
    from hearth.policy.gate import PolicyGate  # noqa: PLC0415

    observed: list[str] = []

    async def refuse(target: ReadTarget) -> Document:
        observed.append(target.url)
        return Document(
            url=target.url,
            final_url=target.url,
            status="blocked",
            http_status=403,
            fetched_at=datetime(2026, 11, 25, tzinfo=UTC),
        )

    a = ReadTarget(source="autotrader", url=_LISTING, role="subject")
    b = ReadTarget(source="autotrader", url=_SECOND, role="detail")
    q = CarQuery(kind="compare", urls=(_LISTING, _SECOND))
    provider = next(p for p in require_providers() if p.key == "autotrader")
    daemon = SimpleNamespace(
        reads=SimpleNamespace(service=SimpleNamespace(gate=PolicyGate(Settings())))
    )
    token = current.set(daemon)  # type: ignore[arg-type]
    try:
        first = await offer_cars._PublicReads().read(refuse, a)
        second = await offer_cars._PublicReads().read(refuse, b)
        assert first.http_status == 403 and observed == [_LISTING]
        (coverage,) = _result(q, provider, b, second).coverage
        assert coverage.status == "refused"
        assert coverage.reason == "Refused less than a minute ago, not asked again."
        monkeypatch.setattr("hearth.daemon.offer_refusals._TTL_S", 0)
        third = await offer_cars._PublicReads().read(refuse, b)
    finally:
        current.reset(token)
    assert third.http_status == 403 and observed == [_LISTING, _SECOND]


def test_check_excludes_history_of_comparables() -> None:
    subject = _report(("make", "Toyota"), ("model", "Camry"), ("year", 2021))
    comparable = _report(("accident_label", "No Accidents"))
    price = subject.model_copy(update={"rows": (*subject.rows, *comparable.rows)})
    assert "No Accidents" not in offer_cars.render_check({"Price": price}, ())


def test_check_displays_whole_dollar_difference() -> None:
    price = _report(
        ("market_position", "within the typical range"),
        ("market_expected_usd", Decimal("25100.60")),
        ("difference_usd", Decimal("-1110.60")),
        ("difference_pct", Decimal("-4.4")),
        ("market_typical_error_pct", Decimal("4.5")),
        ("unique_vehicles", 12),
        ("sample_area", "within 200 mi of ZIP 98402"),
    )
    reply = offer_cars.render_check({"Price": price}, ())
    assert "12 comparables within 200 mi of ZIP 98402" in reply
    assert "expected $25,101" in reply
    assert "$1,111 below expected, 4.4%" in reply
    assert "4.5%" not in reply


def test_attributes_only_check_has_no_vehicle_history_lines() -> None:
    facts = _report(("recalls", "1 model-year campaign"))
    history = HistoryReport(**facts.model_dump(), vin=None, notes=(), unchecked="", paid_menus=())
    reply = offer_cars.render_check({"History": history}, ())
    assert "1 model-year campaign" in reply
    assert "Listing history" not in reply and "Auction past" not in reply
