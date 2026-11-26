"""The listings reply: a capped limit, and one line that sums up the market it found."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from tests.support.reply_service import installed_replies

from hearth.cars.contracts import Claim, Provider, Ref, Report, Row
from hearth.daemon import offer_cars, replies
from hearth.daemon.offer_car_plan import Part
from hearth.daemon.offer_cars import Reader
from hearth.daemon.reply_protocol import ReplyCall
from hearth.daemon.tool_registry import ToolResult
from hearth.daemon.tool_support import current
from hearth.mcp_server import server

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
