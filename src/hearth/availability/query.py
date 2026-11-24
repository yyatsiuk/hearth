"""A dated public URL and the options that can be verified on its result cards."""

import re
from datetime import date, timedelta
from decimal import Decimal
from math import ceil
from pathlib import Path
from typing import Literal, Self
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hearth.availability.airports import airports, search_place
from hearth.availability.compare import google_url
from hearth.availability.direct_hotel import direct_url
from hearth.availability.rail import STATIONS
from hearth.availability_types import CarClass, Kind, Order
from hearth.daemon.schemas import ScrapeRequest
from hearth.models import ScrapeOptions


class Lookup(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")
    kind: Kind
    destination: str = Field(min_length=1, max_length=120)
    start: date
    end: date | None = None
    origin: str | None = None
    adults: int = Field(default=1, ge=1, le=16)
    compare: bool = False
    sort: Order = "price"
    limit: int = Field(default=5, ge=1, le=20)
    max_price: Decimal | None = Field(default=None, gt=0, le=1_000_000, decimal_places=2)
    max_stops: int | None = Field(default=None, ge=0, le=5)
    min_rating: float | None = Field(default=None, gt=0, le=10)
    breakfast: bool = False
    free_cancellation: bool = False
    property_name: str | None = Field(default=None, min_length=1, max_length=150)
    distance_m: int | None = Field(default=None, gt=0, le=100_000)
    pickup_hour: int = Field(default=12, ge=0, le=23)
    dropoff_hour: int = Field(default=12, ge=0, le=23)
    car_class: CarClass | None = None

    @model_validator(mode="after")
    def valid_trip(self) -> Self:
        if self.unsupported:
            return self
        if not all(c.isprintable() for c in self.destination + (self.property_name or "")):
            raise ValueError("Use a printable place or property name")
        if self.end and (
            self.end < self.start or (self.kind in {"hotel", "rental"} and self.end == self.start)
        ):
            raise ValueError("Check the date order. A stay needs at least one night.")
        if self.kind != "car" and (
            self.car_class or self.pickup_hour != 12 or self.dropoff_hour != 12
        ):
            raise ValueError("Pickup hours and car class require a car lookup")
        if self.kind != "hotel" and any(
            (
                self.breakfast,
                self.free_cancellation,
                self.min_rating,
                self.property_name,
                self.distance_m,
            )
        ):
            raise ValueError("Room filters require a hotel lookup")
        if self.kind in {"flight", "calendar"}:
            if (
                self.adults != 1
                or not all(
                    re.fullmatch(r"[A-Za-z]{3}", code)
                    for code in (self.origin or "", self.destination)
                )
                or (self.origin or "").upper() == self.destination.upper()
            ):
                raise ValueError("Flights take two different airport or metro codes and one adult")
        elif self.kind != "train" and (
            self.origin
            or not self.end
            or self.max_stops is not None
            or (self.compare and not (self.kind == "hotel" and self.property_name))
        ):
            raise ValueError(
                "Stays need a destination and checkout. Hotel comparison needs a property name."
            )
        return self

    @property
    def unsupported(self) -> str:
        if self.kind == "calendar":
            if not self.end or (self.end - self.start).days >= 31:
                return "Calendar needs a start and end covering at most 31 consecutive days."
            if self.compare or self.max_stops is not None or self.max_price is not None:
                return "Calendar supports one-way daily lows without itinerary filters."
            if self.limit != 5 or self.sort != "price":
                return "Calendar returns every date tied for the lowest fare in the interval."
        if self.kind == "train" and (
            {(self.origin or "").lower(), self.destination.lower()} != set(STATIONS)
            or self.adults != 1
            or self.end
            or self.compare
            or self.max_stops not in (0, None)
        ):
            return (
                "Train lookup unsupported for this trip. "
                "Use London-Paris either way, direct, one adult, one way."
            )
        if self.kind == "car" and (
            not self.end
            or not re.fullmatch(r"[A-Za-z]{3}", self.destination)
            or self.origin
            or self.compare
            or self.max_stops is not None
            or (self.start == self.end and self.pickup_hour >= self.dropoff_hour)
        ):
            return (
                "Car lookup unsupported for this trip. "
                "Use one airport, return date and local pickup/dropoff hours."
            )
        return ""

    @property
    def location_query(self) -> str:
        if self.property_name:
            if self.destination.casefold() in self.property_name.casefold():
                return self.property_name
            return f"{self.property_name} {self.destination}"
        return self.destination

    @property
    def url(self) -> str:
        if self.unsupported:
            raise ValueError(self.unsupported)
        if self.kind == "car":
            days = f"{self.start}-{self.pickup_hour}h/{self.end}-{self.dropoff_hour}h"
            group = "/SUV" if self.car_class == "suv" else ""
            params = (
                {"sort": "price_a", "currency": "USD"}
                if self.sort == "price"
                else {"currency": "USD"}
            )
            return (
                f"https://www.kayak.com/cars/{self.destination.upper()}/{days}{group}?"
                + urlencode(params)
            )
        if self.kind == "train":
            return "https://www.eurostar.com/search/uk-en?" + urlencode(
                {
                    "origin": STATIONS[str(self.origin).lower()],
                    "destination": STATIONS[self.destination.lower()],
                    "adult": 1,
                    "outbound": str(self.start),
                }
            )
        if self.kind == "calendar":
            return "https://www.alaskaair.com/search/calendar?" + urlencode(
                {
                    "A": 1,
                    "O": str(self.origin).upper(),
                    "D": self.destination.upper(),
                    "OD": str(self.start),
                    "RT": "false",
                    "ShoppingMethod": "calendar",
                }
            )
        if self.kind == "flight":
            route = f"{self.origin}-{self.destination}".upper()
            dates = f"{self.start}/{self.end}" if self.end else str(self.start)
            params = {
                "sort": "price_a" if self.sort == "price" else "bestflight_a",
                "currency": "USD",
            }
            fs = []
            if self.max_stops in (0, 1):
                fs.append("stops=0" if self.max_stops == 0 else "stops=0,1")
            if self.max_price:
                fs.append(f"price=-{ceil(self.max_price)}")
            if fs:
                params["fs"] = ";".join(fs)
            return f"https://www.kayak.com/flights/{route}/{dates}?" + urlencode(params)
        if self.kind == "rental":
            args = {
                "checkin": str(self.start),
                "checkout": str(self.end),
                "adults": str(self.adults),
                "room_types[]": "Entire home/apt",
                "currency": "USD",
            }
            if self.max_price:
                args["price_max"] = str(ceil(self.max_price))
            return (
                "https://www.airbnb.com/s/"
                + quote(self.destination, safe="")
                + "/homes?"
                + urlencode(args)
            )
        return self._hotel_url()

    def _hotel_url(self) -> str:
        filters = [] if self.property_name else ["ht_id=204"]
        if self.free_cancellation:
            filters.append("fc=2")
        # Booking publishes whole score buckets; check fractional cutoffs on each card.
        if self.min_rating is not None and self.min_rating >= 6:
            filters.append(f"review_score={min(int(self.min_rating), 9) * 10}")
        if self.breakfast:
            filters.append("mealplan=1")
        if self.max_price:
            filters.append(f"price=USD-min-{ceil(self.max_price)}-1")
        if self.distance_m:
            filters.append(f"distance={self.distance_m}")
        hotel_args = {
            "ss": self.location_query,
            "checkin": str(self.start),
            "checkout": str(self.end),
            "group_adults": str(self.adults),
            "no_rooms": "1",
            "group_children": "0",
            "selected_currency": "USD",
        }
        if filters:
            hotel_args["nflt"] = ";".join(filters)
        if self.sort == "price" and not self.property_name:
            hotel_args["order"] = "price"
        return "https://www.booking.com/searchresults.html?" + urlencode(hotel_args)

    @property
    def comparison_url(self) -> str:
        if self.kind == "calendar" and self.origin:
            return (
                "https://www.ryanair.com/api/farfnd/v4/oneWayFares/"
                f"{self.origin.upper()}/{self.destination.upper()}/cheapestPerDay?"
                + urlencode({"outboundMonthOfDate": self.start.replace(day=1), "currency": "USD"})
            )
        if self.kind == "hotel" and (url := direct_url(self)):
            return url
        if self.kind != "flight" or not self.origin:
            raise ValueError("Google fare lookup requires a flight")
        if (
            self.compare
            and not self.end
            and self.max_stops is None
            and len(airports(self.origin)) == len(airports(self.destination)) == 1
        ):
            return google_url(self.origin, self.destination, self.start)
        route = f"to {search_place(self.destination)} from {search_place(self.origin)}"
        query = ("Nonstop flights " if self.max_stops == 0 else "Flights ") + route
        dates = f" on {self.start}" + (f" through {self.end}" if self.end else " one way")
        return "https://www.google.com/travel/flights?" + urlencode(
            {"q": query + dates, "hl": "en", "curr": "USD"}
        )

    @property
    def flexible_week_url(self) -> str | None:
        if self.kind != "calendar" or not self.end or (self.end - self.start).days != 6:
            return None
        center = self.start + timedelta(days=3)
        return (
            f"https://www.kayak.com/flights/{str(self.origin).upper()}-{self.destination.upper()}/"
            f"{center}-flexible-3days?sort=price_a&currency=USD"
        )

    def request(self, source: Literal["cli", "mcp"], *, comparison: bool = False) -> ScrapeRequest:
        return ScrapeRequest(
            url=self.comparison_url if comparison else self.url,
            cwd=str(Path.cwd()),
            source=source,
            browser="public",
            options=ScrapeOptions(
                fresh=True,
                fallback=False,
                browser_recovery=False,
                browser_http=False,
                timeout_s=(
                    70
                    if self.kind in {"flight", "car"} and not comparison
                    else 20
                    if self.kind == "calendar" and comparison
                    else 40
                ),
            ),
        )


def same_search(url: str, expected: str) -> bool:
    try:
        actual, wanted = urlsplit(url), urlsplit(expected)
    except ValueError:
        return False
    if (actual.scheme, actual.netloc, actual.path) != (wanted.scheme, wanted.netloc, wanted.path):
        return False
    query = parse_qs(actual.query, keep_blank_values=True)
    required = parse_qs(wanted.query, keep_blank_values=True)
    if (
        actual.netloc == "www.kayak.com"
        and actual.path.startswith("/flights/")
        and "fs" in required
    ):
        # The finalized KAYAK URL can reorder the semicolon-separated filter clauses.
        left, right = query.pop("fs", []), required.pop("fs")
        if (
            len(left) != 1
            or len(right) != 1
            or sorted(left[0].split(";")) != sorted(right[0].split(";"))
        ):
            return False
    return all(query.get(k) == v for k, v in required.items())
