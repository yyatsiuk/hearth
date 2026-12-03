"""Real installed tool validation, report rendering and CLI/MCP parity."""

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies
from typer.testing import CliRunner

from hearth.cli import app
from hearth.daemon import tool_registry
from hearth.daemon.reply_protocol import ReplyCall
from hearth.daemon.tool_registry import ToolResult
from hearth.daemon.tool_support import current
from hearth.mcp_server import server
from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, Provider, ReadTarget, Report
from hearth.offers.cars.reader import PublicReader
from hearth.ports import ScrapeEngine

_QUERY = CarQuery(kind="facts", vin="000TEST023X000341")


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)

    async def read(self: PublicReader, target: ReadTarget) -> Document:
        assert target.source == "vpic"
        data = {
            "Count": 1,
            "Results": [
                {
                    "VIN": _QUERY.vin,
                    "ErrorCode": "0",
                    "Make": "HONDA",
                    "Model": "ACCORD",
                    "ModelYear": "2003",
                    "BodyClass": "Coupe",
                }
            ],
        }
        return Document(
            url=target.url,
            final_url=target.url,
            status="ok",
            content_type="json",
            markdown=json.dumps(data),
            fetched_at=datetime(2026, 11, 25, tzinfo=UTC),
        )

    # The fixture reply service has no real engine. Give its per-call service the
    # placeholder constructor argument; only the transport read above is stubbed.
    from hearth.daemon import replies  # noqa: PLC0415

    run = replies._run

    async def fixture_run(name: str, body: ReplyCall) -> ToolResult:
        current.get().reads.service.engine = None  # type: ignore[assignment]
        return await run(name, body)

    monkeypatch.setattr(replies, "_run", fixture_run)
    monkeypatch.setattr(PublicReader, "__call__", read)


async def test_cli_json_and_mcp_agree(installed: None) -> None:
    server.use_tools("all")
    try:
        assert "offers" in {tool.name for tool in await server.list_tools()}
        mcp = await server.call_tool("offers", {"kind": "facts", "vin": _QUERY.vin})
        prefix = ["offers", "facts", "--vin", str(_QUERY.vin)]
        cli = await asyncio.to_thread(CliRunner().invoke, app, prefix)
        raw = await asyncio.to_thread(CliRunner().invoke, app, [*prefix, "--json"])
        assert cli.exit_code == raw.exit_code == 0, (cli.output, raw.output)
        assert mcp.content[0].type == "text"
        assert cli.stdout.rstrip() == mcp.content[0].text
        legacy = await asyncio.to_thread(CliRunner().invoke, app, ["cars", *prefix[1:]])
        assert legacy.exit_code == 0
        assert legacy.stdout == cli.stdout
        report = Report.model_validate_json(raw.stdout)
        assert report.eligible == 1
        assert any(c.field == "year" and c.value == 2003 for c in report.rows[0].claims)
    finally:
        server.use_tools("all")


async def test_invalid_arguments_do_not_echo_url_or_unknown_keys(installed: None) -> None:
    arguments = {"kind": "facts", "urls": ["https://name@example.com/private?phone=secret"]}
    with pytest.raises(ToolError, match="Check urls") as error:
        await server.call_tool("offers", arguments)
    assert "name@" not in str(error.value)
    assert "secret" not in str(error.value)
    with pytest.raises(ToolError, match="Check radius_mi"):
        await server.call_tool("offers", {"kind": "listings", "radius_mi": True})


async def test_existing_session_keeps_using_its_old_tool(installed: None) -> None:
    # Keep the actual facade alive on an older catalog and forward through the new daemon.
    server.use_tools("all")
    latest = tool_registry.catalog("all")
    server._seen = latest.model_copy(
        update={
            "revision": "previous",
            "tools": (
                *(t for t in latest.tools if t["name"] != "offers"),
                {"name": "availability"},
                {"name": "cars"},
            ),
        }
    )
    try:
        result = await server.call_tool("cars", {"kind": "facts", "vin": _QUERY.vin})
        assert result.content[0].type == "text"
        assert result.content[1].type == "text"
        assert result.content[1].text.endswith("availability, cars, offers")
        offers = await server.call_tool("offers", {"kind": "facts", "vin": _QUERY.vin})
        assert offers.content == result.content[:1]
    finally:
        server.use_tools("all")


def test_old_travel_cli_keeps_its_own_arguments() -> None:
    result = CliRunner().invoke(app, ["availability", "--help"])
    assert result.exit_code == 0
    assert "--start" in result.stdout
    assert "--pickup-hour" in result.stdout
    assert "--vin" not in result.stdout


async def test_car_tool_table_documents_actual_default_limits(
    installed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: dict[str, int] = {}
    initialize = PublicReader.__init__

    def capture(
        self: PublicReader, engine: ScrapeEngine, q: CarQuery, *, families: tuple[Provider, ...]
    ) -> None:
        limits[q.kind] = q.limit
        initialize(self, engine, q, families=families)

    monkeypatch.setattr(PublicReader, "__init__", capture)
    await server.call_tool("offers", {"kind": "listings"})
    await server.call_tool("offers", {"kind": "facts", "vin": _QUERY.vin})
    assert limits == {"listings": 10, "facts": 5}
    design = Path(__file__).parents[4] / "docs" / "DESIGN.md"
    content = await asyncio.to_thread(design.read_text)
    entry = next(line for line in content.splitlines() if line.startswith("| `offers` |"))
    assert re.search(
        rf"`limit` \({limits['listings']} for listings, {limits['facts']} otherwise\)", entry
    )


async def test_offers_car_filters_match_the_legacy_mcp_request(
    installed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    queries: list[CarQuery] = []
    initialize = PublicReader.__init__

    def capture(
        self: PublicReader, engine: ScrapeEngine, q: CarQuery, *, families: tuple[Provider, ...]
    ) -> None:
        queries.append(q)
        initialize(self, engine, q, families=families)

    monkeypatch.setattr(PublicReader, "__init__", capture)
    shared = {"kind": "facts", "vin": _QUERY.vin, "limit": 2}
    old = await server.call_tool(
        "cars", {**shared, "zip": "98101", "radius_mi": 50, "price_usd": [10000, 25000]}
    )
    new = await server.call_tool(
        "offers",
        {
            **shared,
            "destination": "98101",
            "distance_m": 80468,
            "min_price": 10000,
            "max_price": 25000,
        },
    )
    assert new.content == old.content
    flags = [
        "offers",
        "facts",
        "--vin",
        str(_QUERY.vin),
        "--destination",
        "98101",
        "--distance-m",
        "80468",
        "--min-price",
        "10000",
        "--max-price",
        "25000",
        "--limit",
        "2",
    ]
    cli = await asyncio.to_thread(CliRunner().invoke, app, flags)
    assert cli.exit_code == 0 and cli.stdout == new.content[0].text + "\n"
    assert len(queries) == 3 and queries[0] == queries[1] == queries[2]
