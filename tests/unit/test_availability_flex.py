import json
from dataclasses import replace
from datetime import date, timedelta

from hearth.engine.snapshot.model import Node, Rect
from hearth.offers.availability import Lookup
from hearth.offers.availability.flex_calendar import flex_state, poll_grid

_BOX = Rect(0, 0, 60, 16)


def _text(value: str) -> Node:
    return Node("#text", text=value, rect=_BOX)


def _search() -> dict[str, object]:
    def location(code: str) -> dict[str, object]:
        return {"isNearby": False, "locations": [{"airportCode": code}]}

    return {
        "tripType": "oneway",
        "isUsingFlexDates": True,
        "travelers": {
            "adults": 1,
            "seniors": 0,
            "students": 0,
            "youth": 0,
            "child": 0,
            "seatInfant": 0,
            "lapInfant": 0,
            "childAges": [],
        },
        "legs": [
            {
                "origin": location("AAA"),
                "destination": location("BBB"),
                "date": "2027-01-14",
                "flexDate": "THREE_DAYS_BEFORE_AFTER",
            }
        ],
    }


def test_flexible_week_binds_each_visible_price_to_the_requested_date_and_party() -> None:
    trip = Lookup(
        kind="calendar", origin="AAA", destination="BBB", start="2027-01-11", end="2027-01-17"
    )
    url = trip.flexible_week_url
    assert url is not None
    headers = []
    cells = []
    for i in range(7):
        day = date(2027, 1, 11) + timedelta(days=i)
        col = {"aria-colindex": str(i + 1)}
        header = f"head-{i}"
        cell = f"ffdg_{day:%Y%m%d}"
        headers.append(
            Node(
                "div",
                col | {"role": "columnheader", "id": header},
                rect=_BOX,
                children=(_text(f"{day:%a, %b} {day.day}"),),
            )
        )
        cells.append(
            Node(
                "div",
                col | {"role": "gridcell", "id": cell, "aria-labelledby": f"{header} {cell}"},
                rect=_BOX,
                children=(_text(f"${100 + i}"),),
            )
        )

    def grid(prices: list[Node], *, party: int = 1, status: str = "Results ready.") -> Node:
        state = _search()
        travelers = state["travelers"]
        assert isinstance(travelers, dict)
        travelers["adults"] = party
        script = Node(
            "script",
            {"id": "jsonData_R9DataStorage", "type": "application/json"},
            children=(_text(json.dumps({"serverData": {"FlightSearchStatus": state}})),),
        )
        rows = (
            Node("div", {"role": "row", "aria-rowindex": "1"}, children=tuple(headers)),
            Node("div", {"role": "row", "aria-rowindex": "2"}, children=tuple(prices)),
        )
        calendar = Node(
            "div",
            {
                "role": "grid",
                "aria-label": (
                    "Flex dates price grid. Columns are departure dates, rows are return dates."
                ),
            },
            rect=_BOX,
            children=rows,
        )
        return Node(
            "main",
            children=(
                Node("div", {"id": "hiddenAlertContainer"}, children=(_text(status),)),
                script,
                calendar,
            ),
        )

    assert json.loads(flex_state(grid(cells), url))["2027-01-13"] == "102"
    assert not flex_state(grid(cells, status="75% complete"), url)
    assert not flex_state(grid(cells, party=2), url)
    assert not flex_state(grid(cells), url.replace("AAA-BBB", "BBB-AAA"))
    assert not flex_state(grid(cells[::-1]), url)
    disabled = replace(cells[0], attrs=cells[0].attrs | {"aria-disabled": "true"})
    assert "2027-01-11" not in json.loads(flex_state(grid([disabled, *cells[1:]]), url))
    assert not flex_state(grid(cells), url.replace("USD", "EUR"))

    pending = grid(cells, status="25% complete.")
    entries = {
        f"202701{11 + i}": {
            "departFilterValue": f"202701{11 + i}",
            "disabled": False,
            "placeholder": False,
            "price": {"price": 100 + i, "currency": "USD"},
        }
        for i in range(7)
    }
    poll = {
        "status": "complete",
        "searchUrl": {"url": "/flights/AAA-BBB/2027-01-14-flexible"},
        "priceMode": "per-person",
        "searchStatus": {"passengerDetails": [{"type": "ADT"}]},
        "flexMatrix": {"flexMatrixData": {"matrixEntries": entries}},
    }
    assert json.loads(poll_grid(pending, url, poll)) == json.loads(flex_state(grid(cells), url))
    for bad in (
        poll | {"status": "first-phase"},
        poll | {"searchUrl": {"url": "/flights/BBB-AAA/2027-01-14-flexible"}},
        poll | {"searchStatus": {"passengerDetails": [{"type": "CHD"}]}},
    ):
        assert not poll_grid(pending, url, bad)
    entries["20270111"]["price"] = {"price": 9, "currency": "USD"}
    assert "2027-01-11" not in json.loads(poll_grid(pending, url, poll))
