from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import ValidationError

from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.offers.availability import Lookup, render_lookup
from tests.support.reply_service import installed_replies


def lookup(**values: object) -> Lookup:
    return Lookup.model_validate(
        {"kind": "flight", "origin": "SFO", "destination": "JFK", "start": "2027-01-15", **values}
    )


def sample(trip: Lookup, body: str) -> Document:
    return Document(
        url=trip.url,
        final_url=trip.url,
        links=(trip.url,),
        status="ok",
        fetched_at=datetime(2026, 11, 23, tzinfo=UTC),
        title="SFO to JFK, 1/15",
        markdown=body,
    )


def card(air: str, price: int, stops: str = "nonstop", day: str = "2027-01-15") -> str:
    link = f"https://www.kayak.com/flights/SFO-JFK/{day}/details/sample"
    return (
        f"1. 1:00 pm \u2013 9:30 pm\n\n   {air}\n\n   {stops}\n\n"
        + ("   DEN 0h 45m layover, Denver\n\n" if stops != "nonstop" else "")
        + f"   5h 30m\n\n   SFO\n\n   \\-\n\n   JFK\n\n"
        f"[${price}]({link})\n\nBasic\n\n[Select]({link})\n\n"
    )


def test_sort_filter_limit_and_link_identity() -> None:
    body = (
        "Prices are per person\n\n"
        + card("First Air", 300)
        + card("Low Air", 100, "1 stop")
        + card("Middle Air", 150)
        + card("Wrong Day Air", 5, day="2027-01-16")
    )
    trip = lookup(limit=2)
    out = render_lookup(trip, sample(trip, body))
    assert "First Air 300" in out
    printed = "\n".join(line for line in out.splitlines() if line.startswith("- "))
    assert "price" in out and printed.index("Low Air") < printed.index("Middle Air")
    assert (
        "DEN" in out and "5h 30m" in out and "First Air" not in printed and "Wrong Day" not in out
    )
    missing_airport = body.replace("DEN 0h 45m layover, Denver", "Airport unavailable")
    assert "Low Air" not in render_lookup(trip, sample(trip, missing_airport))
    trip = lookup(sort="site", max_stops=0, max_price=250)
    out = render_lookup(trip, sample(trip, body))
    assert "Middle Air" in out and "Low Air" not in out and "First Air" not in out
    trip = lookup(sort="site", limit=1)
    assert "First Air" in render_lookup(trip, sample(trip, body))
    trip = lookup(limit=7)
    more = "Prices are per person\n\n" + "".join(card("Sample", i) for i in range(80, 88))
    out = render_lookup(trip, sample(trip, more))
    assert "7 of 8" in out and "- 86 ·" in out and "- 87 ·" not in out


@pytest.mark.parametrize(
    "pending",
    [
        "50% complete.",
        "Comparing matches from 0 partners",
        "Loading...",
        "Finding train times",
        "Spinner",
    ],
)
def test_unfinished_page_never_quotes_a_visible_price(pending: str) -> None:
    trip = lookup()
    out = render_lookup(
        trip, sample(trip, pending + "\n\n" + card("Sample Air", 211) + "Prices are per person")
    )
    assert "partial" in out.lower() and "211" not in out


def test_source_filters_and_validation() -> None:
    trip = Lookup.model_validate(
        {
            "kind": "hotel",
            "destination": "Lisbon",
            "start": "2027-02-09",
            "end": "2027-02-12",
            "adults": 2,
            "free_cancellation": True,
            "min_rating": 8,
            "breakfast": True,
            "max_price": 150,
            "distance_m": 805,
        }
    )
    q = parse_qs(urlsplit(trip.url).query)
    assert set(q["nflt"][0].split(";")) == {
        "ht_id=204",
        "fc=2",
        "review_score=80",
        "mealplan=1",
        "price=USD-min-150-1",
        "distance=805",
    }
    assert q["order"] == ["price"]
    assert "order" not in parse_qs(urlsplit(trip.model_copy(update={"sort": "site"}).url).query)
    assert parse_qs(urlsplit(lookup(sort="site").url).query)["sort"] == ["bestflight_a"]
    assert parse_qs(urlsplit(lookup().url).query)["sort"] == ["price_a"]
    assert parse_qs(urlsplit(lookup(max_stops=1).url).query)["fs"] == ["stops=0,1"]
    for bad in [{"limit": 21}, {"max_price": 0}, {"breakfast": True}, {"max_stops": -1}]:
        with pytest.raises(ValidationError):
            lookup(**bad)


@pytest.mark.parametrize("kind", ["train", "car"])
async def test_unverified_sources_return_one_line_without_a_read(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed_replies(monkeypatch)
    result = await mcp_server.server.call_tool(
        "offers", {"kind": kind, "destination": "Paris", "start": "2027-02-12"}
    )
    assert len(result.content) == 1 and "unsupported" in result.content[0].text
    assert len(result.content[0].text.splitlines()) == 1


def test_return_compare_keeps_single_source_quote_and_names_the_limit() -> None:
    trip = lookup(end="2027-01-22", compare=True)
    one = card("Sample", 200)
    parts = one.split("\n\n[$", 1)
    back = (
        parts[0]
        .replace("1. ", "2. ")
        .replace("SFO", "XXX")
        .replace("JFK", "SFO")
        .replace("XXX", "JFK")
    )
    body = (parts[0] + "\n" + back + "\n\n[$" + parts[1]).replace(
        "2027-01-15/details", "2027-01-15/2027-01-22/details"
    )
    doc = sample(trip, "Prices are per person\n\n" + body).model_copy(
        update={"title": "SFO to JFK, 1/15 \u2013 1/22"}
    )
    text = render_lookup(trip, doc)
    assert "- 200" in text and "JFK→SFO" in text and "Round-trip comparison unsupported" in text
    bad = doc.model_copy(update={"markdown": doc.markdown.replace("/2027-01-22/", "/2027-01-23/")})
    assert "- 200" not in render_lookup(trip, bad)
