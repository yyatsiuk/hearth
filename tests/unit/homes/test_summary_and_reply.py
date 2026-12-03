"""The summary numbers, the reply's header and rows, and the offers routing."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies
from tests.unit.homes.fixtures import STAMP, listing, next_data, page, query, snapshot

from hearth.daemon import offer_homes
from hearth.engine.snapshot.model import PageSnapshot
from hearth.mcp.server import server
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget
from hearth.offers.homes import service
from hearth.offers.homes.analysis import homes
from hearth.offers.homes.contracts import HomeReport, SourceCount
from hearth.offers.homes.render import render
from hearth.offers.homes.service import _outcome
from hearth.offers.homes.summary import summary_line


def _units(*rents: int, basis: str = "unit", first: int = 0) -> tuple:
    return tuple(
        listing(
            "zillow",
            str(i),
            address=f"{i} A St",
            zip="98102",
            rent_usd=rent,
            price_basis=basis,
            beds=1,
        )
        for i, rent in enumerate(rents, start=first)
    )


def test_summary_counts_units_and_starting_prices_apart() -> None:
    q = query(destination="98102")
    rows = (*_units(1500, 1700, 1800, 2000, 2400), *_units(1400, 1600, basis="from", first=5))
    line = summary_line(q, homes(q, rows))
    assert line is not None
    assert line.startswith(
        "Rents in bounds · 5 units · median $1,800 · middle half $1,700 to $2,000"
    )
    assert (
        "from $1,500" in line
        and "2 buildings advertise a starting price from $1,400 (a building's lowest" in line
    )
    assert line.endswith("by beds: 1 bd 5 from $1,500")


def test_sale_summary_gives_price_per_square_foot_from_five_homes() -> None:
    q = query("sale", destination="78704")
    rows = tuple(
        listing(
            "redfin",
            str(i),
            address=f"{i} B St",
            zip="78704",
            ask_usd=400000 + i * 50000,
            price_basis="unit",
            beds=3,
            sqft=1000,
        )
        for i in range(5)
    )
    line = summary_line(q, homes(q, rows))
    assert line is not None and "median $500/sqft (5 homes)" in line


def test_few_homes_give_the_count_and_the_cheapest_only() -> None:
    q = query(destination="98102")
    assert (
        summary_line(q, homes(q, _units(2000, 1500))) == "Rents in bounds · 2 units · from $1,500"
    )


def test_reply_has_header_counts_rows_and_sources() -> None:
    q = query(destination="98102", price=(None, 1900))
    found = homes(q, _units(1500, 2400))
    report = HomeReport(
        homes=found,
        coverage=(),
        listings=2,
        sources=(SourceCount(source="zillow", rows=2, in_bounds=1),),
    )
    text = render(q, report)
    head, summary, *_ = text.splitlines()
    assert head.endswith(
        "2 listings read · 2 distinct homes · 1 in bounds · 0 could not be checked"
    )
    assert summary == "Rents in bounds · 1 unit · from $1,500"
    assert "1. 0 A St, 98102 · 1 bd · $1,500/mo [Zillow]" in text
    assert "$2,400" not in text  # out of bounds rows are counted, not shown
    assert text.endswith("Sources: Zillow 2 rows, 1 in bounds")


async def test_home_rent_goes_through_offers(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    item = {
        "zpid": "1",
        "statusType": "FOR_RENT",
        "detailUrl": "https://www.zillow.com/homedetails/1_zpid/",
        "addressStreet": "1 A St Unit 2",
        "addressCity": "Seattle",
        "addressState": "WA",
        "addressZipcode": "98102",
        "unformattedPrice": 1800,
        "beds": 1,
        "baths": 1,
    }
    data = {
        "props": {
            "pageProps": {
                "searchPageState": {
                    "cat1": {"searchResults": {"listResults": [item]}, "searchList": {}}
                }
            }
        }
    }
    nearby = {
        "url": "/home/2-b-st",
        "location": {
            "streetAddress": "2 B St",
            "city": "Seattle",
            "stateCode": "WA",
            "zipCode": "98102",
        },
        "price": {"price": 1700},
    }
    pages = {"zillow": data, "trulia": {"props": {"searchData": {"homes": [nearby]}}}}
    read: list[str] = []

    async def fake(
        engine: object, pool: object, target: ReadTarget
    ) -> tuple[Document, PageSnapshot | None]:
        read.append(target.source)
        if target.source not in pages:
            return Document(
                url=target.url, final_url=target.url, status="error", fetched_at=STAMP
            ), None
        found = page(target.url, "Rentals", title="Rentals in 98102")
        return found, snapshot(target.url, next_data(pages[target.source]))

    monkeypatch.setattr(offer_homes, "read_page", fake)
    reply = await server.call_tool(
        "offers", {"kind": "home_rent", "destination": "98102", "beds": 1, "max_price": 2500}
    )
    text = reply.content[0].text
    # Zillow, Zumper and Rent. are asked once Trulia's listings name the ZIP's city.
    assert set(read[:3]) == {"redfin", "trulia", "hotpads"}
    assert set(read[3:]) == {"zillow", "zumper", "rentcom"}
    assert "2 listings read" in text and "$1,800/mo [Zillow]" in text
    assert "Redfin gave nothing: Public read failed: error" in text
    with pytest.raises(ToolError, match="beds"):
        await server.call_tool(
            "offers", {"kind": "home_rent", "destination": "98102", "beds": "two"}
        )
    with pytest.raises(ToolError, match="does not take make"):
        await server.call_tool(
            "offers", {"kind": "home_sale", "destination": "98102", "make": "Ford"}
        )
    with pytest.raises(ToolError, match="sold applies to home_sale"):
        await server.call_tool(
            "offers", {"kind": "home_rent", "destination": "98102", "state": "sold"}
        )


def test_an_empty_answer_is_said_and_gives_no_rows() -> None:
    url = "https://www.redfin.com/zipcode/78704"
    doc = Document(url=url, final_url=url, fetched_at=STAMP, status="ok", http_status=202)
    found, item = _outcome(
        query("sale", "78704"),
        ReadTarget(source="redfin", url=url, role="inventory"),
        doc,
        snapshot(url),
        None,
    )
    assert (
        not found.rows
        and item.status == "empty"
        and item.reason == "The page was empty (HTTP 202)."
    )


async def test_an_empty_202_is_read_once_more_then_said(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def read(target: ReadTarget) -> tuple[Document, PageSnapshot | None]:
        calls.append(target.source)
        doc = Document(
            url=target.url, final_url=target.url, fetched_at=STAMP, status="ok", http_status=202
        )
        return doc, snapshot(target.url)

    q = query("sale", "60657", state="sold")
    monkeypatch.setattr(service, "_RETRY_S", 0.0)
    report = await service.research_homes(q, read)
    assert calls.count("redfin") == 2
    text = render(q, report)
    first = text.splitlines()[0]
    assert "no listing was read" in first and "also on a second read" in first
