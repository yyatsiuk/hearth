"""Caller-facing diagnoses, exercised through the installed CLI and MCP tool."""

import asyncio
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from typer.testing import CliRunner

from hearth import cli
from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.offers.availability import render_lookup
from hearth.tools.requests import ScrapeRequest
from tests.support.reply_service import installed_replies
from tests.unit.test_availability_options import card, lookup, sample


def test_cli_names_only_the_missing_hotel_comparison_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    result = CliRunner().invoke(
        cli.app,
        [
            "offers",
            "hotel",
            "Lisbon, Portugal",
            "--start",
            "2027-01-15",
            "--end",
            "2027-01-17",
            "--compare",
        ],
    )
    assert result.exit_code == 1
    assert "--property-name" in result.output
    assert "checkout" not in result.output and "validation error" not in result.output


@pytest.mark.parametrize(
    ("arguments", "argument"),
    [
        ({"compare": True}, "property_name"),
        ({"adults": 0}, "adults"),
    ],
)
async def test_mcp_validation_names_the_input(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any], argument: str
) -> None:
    installed_replies(monkeypatch)
    result = await mcp_server.server.call_tool(
        "offers",
        {
            "kind": "hotel",
            "destination": "Lisbon",
            "start": "2027-01-15",
            "end": "2027-01-17",
            **arguments,
        },
    )
    reply = result.content[0].text
    assert argument in reply
    assert "validation error" not in reply and "Lookup" not in reply and "\n" not in reply


async def test_malformed_mcp_date_keeps_its_tool_error(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    with pytest.raises(ToolError, match="Use YYYY-MM-DD for start") as error:
        await mcp_server.server.call_tool(
            "offers", {"kind": "hotel", "destination": "Lisbon", "start": "tomorrow"}
        )
    assert "validation error" not in str(error.value)


async def test_both_help_surfaces_distinguish_homes_cars_and_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    catalog = await mcp_server.server.list_tools()
    tool = next(t for t in catalog if t.name == "offers")
    help_result = CliRunner().invoke(cli.app, ["offers", "--help"], terminal_width=120)
    assert help_result.exit_code == 0
    for description in (help_result.output, tool.description or ""):
        help_text = " ".join(description.lower().split())
        assert "vacation home" in help_text and "rental car" in help_text
        assert "london" in help_text and "paris" in help_text and "one way" in help_text


async def test_travel_reply_is_identical_through_offers_and_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trip = lookup()
    doc = sample(trip, "Prices are per person\n\n" + card("Sample Air", 200))

    async def scrape(request: ScrapeRequest) -> Document:
        assert request.url == trip.url
        return doc

    installed_replies(monkeypatch, scrape=scrape)
    monkeypatch.setattr("hearth.output.reply_text.secrets.token_hex", lambda size: "0" * (size * 2))
    arguments = trip.model_dump(mode="json", exclude_unset=True)
    original = await mcp_server.server.call_tool("availability", arguments)
    offers = await mcp_server.server.call_tool("offers", arguments)
    assert offers == original
    reply = offers.content[0].text
    assert "- 200" in reply and "Sample Air" in reply
    flags = ["flight", "JFK", "--origin", "SFO", "--start", "2027-01-15"]
    for command in ("availability", "offers"):
        result = await asyncio.to_thread(CliRunner().invoke, cli.app, [command, *flags])
        assert result.exit_code == 0
        assert result.stdout == reply + "\n"


def test_empty_flight_explains_verified_local_rejections_and_return_limit() -> None:
    trip = lookup(max_price=180)
    doc = sample(trip, "Prices are per person\n\n" + card("Test Air", 200))
    answer = render_lookup(trip, doc)
    assert "max_price" in answer and "1 offer" in answer
    trip = lookup(end="2027-01-18", max_stops=0, compare=True)
    assert "one-way comparison" in render_lookup(trip, sample(trip, ""))


def test_room_absence_distinguishes_filters_place_and_unreadable_source() -> None:
    trip = lookup(
        kind="hotel",
        origin=None,
        destination="Lisbon",
        end="2027-01-17",
        free_cancellation=True,
    )
    item = (
        "https://www.booking.com/hotel/pt/sample.html?checkin=2027-01-15&checkout=2027-01-17"
        "&group_adults=1&group_children=0&no_rooms=1"
    )
    card_text = (
        "## Property Type\n\n[x]\n\nHotels\n"
        f"### [Test Inn Opens in new window]({item})\n[LisbonShow on map]({item})\n"
        "#### Twin Room\n2 nights, 1 adult\nPrice $120\n"
        f"[See availability]({item})"
    )
    doc = sample(trip, card_text).model_copy(update={"title": "Search results: Lisbon."})
    reply = render_lookup(trip, doc)
    assert "free_cancellation" in reply and "1 offer" in reply
    elsewhere = doc.model_copy(update={"markdown": card_text.replace("LisbonShow", "PortoShow")})
    reply = render_lookup(trip, elsewhere)
    assert "destination" in reply and "Lisbon" in reply and "free_cancellation" not in reply
    no_prices = doc.model_copy(update={"markdown": "## Property Type\n\n[x]\n\nHotels"})
    assert "source" in render_lookup(trip, no_prices).lower()


@pytest.mark.parametrize("selector", [{"query": "Example Air"}, {"features": ["Example Air"]}])
async def test_flight_rejects_an_airline_in_other_kinds_selectors(
    monkeypatch: pytest.MonkeyPatch, selector: dict[str, Any]
) -> None:
    installed_replies(monkeypatch)
    with pytest.raises(ToolError, match="Flights have no airline filter"):
        await mcp_server.server.call_tool(
            "offers",
            {
                "kind": "flight",
                "origin": "SFO",
                "destination": "JFK",
                "start": "2027-01-15",
                **selector,
            },
        )
