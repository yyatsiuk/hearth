"""One public search URL per request. The daemon retains admission, pacing and the browser."""

import re
from datetime import date
from pathlib import Path
from typing import Literal, Self
from urllib.parse import parse_qs, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

from hearth.availability.compare import google_url
from hearth.daemon.schemas import ScrapeRequest
from hearth.models import ScrapeOptions

type Kind = Literal["flight", "hotel"]


class Lookup(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, extra="forbid")
    kind: Kind
    destination: str = Field(min_length=1, max_length=120)
    start: date
    end: date | None = None
    origin: str | None = None
    adults: int = Field(default=1, ge=1, le=2)
    compare: bool = False

    @model_validator(mode="after")
    def valid_trip(self) -> Self:
        if self.compare and (self.kind != "flight" or self.end is not None):
            raise ValueError("Two-source comparison is supported for one-way flights only")
        if self.end and (
            self.end < self.start or (self.kind == "hotel" and self.end == self.start)
        ):
            raise ValueError("Check the date order. A hotel stay needs at least one night.")
        if self.kind == "hotel":
            if self.origin is not None or not self.end:
                raise ValueError("Hotels take a destination city, check-in and check-out")
            if not all(c.isprintable() for c in self.destination):
                raise ValueError("Use a city name")
        elif (
            self.adults != 1
            or not all(
                re.fullmatch(r"[A-Za-z]{3}", airport)
                for airport in (self.origin or "", self.destination)
            )
            or (self.origin or "").upper() == self.destination.upper()
        ):
            raise ValueError("Flights take two different three-letter airport codes and one adult")
        return self

    @property
    def url(self) -> str:
        if self.kind == "flight":
            route = f"{self.origin}-{self.destination}".upper()
            dates = f"{self.start}/{self.end}" if self.end else str(self.start)
            return f"https://www.kayak.com/flights/{route}/{dates}?sort=bestflight_a&currency=USD"
        return "https://www.booking.com/searchresults.html?" + urlencode(
            {
                "ss": self.destination,
                "checkin": self.start,
                "checkout": self.end,
                "group_adults": self.adults,
                "no_rooms": 1,
                "group_children": 0,
                "selected_currency": "USD",
                "nflt": "ht_id=204",  # Booking.com property type: hotels.
            }
        )

    @property
    def comparison_url(self) -> str:
        if not self.compare or not self.origin:
            raise ValueError("Comparison requires a one-way flight")
        return google_url(self.origin, self.destination, self.start)

    def request(self, source: Literal["cli", "mcp"], *, comparison: bool = False) -> ScrapeRequest:
        return ScrapeRequest(
            url=self.comparison_url if comparison else self.url,
            cwd=str(Path.cwd()),
            source=source,
            browser="public",
            options=ScrapeOptions(
                fresh=True, fallback=False, browser_recovery=False, browser_http=False, timeout_s=40
            ),
        )


def same_search(url: str, expected: str) -> bool:
    try:
        actual, wanted = urlsplit(url), urlsplit(expected)
    except ValueError:
        return False
    query = parse_qs(actual.query, keep_blank_values=True)
    return (actual.scheme, actual.netloc, actual.path) == (
        wanted.scheme,
        wanted.netloc,
        wanted.path,
    ) and all(query.get(k) == v for k, v in parse_qs(wanted.query).items())
