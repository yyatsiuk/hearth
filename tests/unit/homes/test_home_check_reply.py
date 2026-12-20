"""home_check through the offers tool: attributes, a listing page, refusals and arguments."""

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from tests.support.reply_service import installed_replies
from tests.unit.homes.fixtures import STAMP, next_data, page, snapshot

from hearth.daemon import offer_homes
from hearth.engine.snapshot.page import PageSnapshot
from hearth.mcp.server import server
from hearth.models import Document
from hearth.offers.cars.contracts import ReadTarget


def _units(count: int) -> dict[str, object]:
    items = [
        {
            "zpid": str(i),
            "statusType": "FOR_RENT",
            "detailUrl": f"https://www.zillow.com/homedetails/{i}_zpid/",
            "addressStreet": f"{100 + i} Kip St Unit {i}",
            "addressCity": "Chicago",
            "addressState": "IL",
            "addressZipcode": "60614",
            "unformattedPrice": 5000 + 150 * i,
            "beds": 2,
            "baths": 2,
            "area": 1000 + 10 * i,
            "relaxed": False,
        }
        for i in range(count)
    ]
    state = {"cat1": {"searchResults": {"listResults": items}, "searchList": {}}}
    return {"props": {"pageProps": {"searchPageState": state}}}


def _reader(monkeypatch: pytest.MonkeyPatch, units: int, listing: tuple | None = None) -> list[str]:
    asked: list[str] = []

    async def fake(
        engine: object, pool: object, target: ReadTarget
    ) -> tuple[Document, PageSnapshot | None]:
        asked.append(target.url)
        if target.role == "detail" and listing is not None:
            return listing
        if target.source != "zillow":
            return Document(
                url=target.url, final_url=target.url, status="error", fetched_at=STAMP
            ), None
        doc = page(target.url, "Rentals", title="Rental Listings in Fernbrook Yards Chicago")
        return doc, snapshot(target.url, next_data(_units(units)))

    monkeypatch.setattr(offer_homes, "read_page", fake)
    return asked


async def test_check_by_attributes_gives_the_position(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    _reader(monkeypatch, 10)
    arguments = {
        "kind": "home_check",
        "destination": "Fernbrook Yards, Chicago, IL",
        "beds": 2,
        "baths": 2,
        "sqft": 1050,
        "max_price": 5200,
    }
    text = (await server.call_tool("offers", arguments)).content[0].text
    first, second = text.splitlines()[:2]
    assert (
        first == "Rent check · 2 bd · 2 ba · 1,050 sqft · $5,200/mo · Fernbrook Yards, Chicago, IL"
    )
    assert second.startswith("Below the typical range: 10 comparable units · median $5,675")
    assert "Nearest comparables:" in text


@pytest.mark.parametrize(
    ("code", "status", "said"),
    [
        (429, "blocked", "the listing page is rate limiting reads; read it again later (HTTP 429)"),
        (407, "error", "the listing page could not be read (HTTP 407)"),
    ],
)
async def test_a_rate_limited_listing_page_says_wait_not_refused(
    monkeypatch: pytest.MonkeyPatch, code: int, status: str, said: str
) -> None:
    installed_replies(monkeypatch)
    url = "https://www.zumper.com/listings/1p/x"
    limited = Document(url=url, final_url=url, status=status, http_status=code, fetched_at=STAMP)
    _reader(monkeypatch, 3, (limited, None))
    arguments = {
        "kind": "home_check",
        "urls": [url],
        "destination": "Fernbrook Yards, Chicago, IL",
        "beds": 2,
        "max_price": 5200,
    }
    text = (await server.call_tool("offers", arguments)).content[0].text
    assert f"Listing: {said}; checked from the attributes given." in text
    assert "was refused" not in text


async def test_a_refused_listing_page_is_named_and_the_check_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed_replies(monkeypatch)
    url = "https://www.zumper.com/listings/1p/x"
    refused = Document(url=url, final_url=url, status="blocked", http_status=403, fetched_at=STAMP)
    _reader(monkeypatch, 3, (refused, None))
    arguments = {
        "kind": "home_check",
        "urls": [url],
        "destination": "Fernbrook Yards, Chicago, IL",
        "beds": 2,
        "max_price": 5200,
    }
    text = (await server.call_tool("offers", arguments)).content[0].text
    assert (
        "Listing: the listing page was refused (HTTP 403); checked from the attributes given."
        in text
    )
    assert text.splitlines()[1].startswith(
        "Rough (fewer than 8 comparables): within the typical range"
    )


async def test_check_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    installed_replies(monkeypatch)
    with pytest.raises(ToolError, match="home_check topics: rent, sale"):
        await server.call_tool(
            "offers", {"kind": "home_check", "destination": "60614", "beds": 2, "topic": "sold"}
        )
    with pytest.raises(ToolError, match="one listing address in urls, or destination and beds"):
        await server.call_tool("offers", {"kind": "home_check", "beds": 2})
    with pytest.raises(ToolError, match="does not take features"):
        await server.call_tool(
            "offers", {"kind": "home_check", "destination": "60614", "features": ["x"]}
        )
