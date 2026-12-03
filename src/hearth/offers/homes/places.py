"""Destinations for homes: parse the caller's place and check a listing against it."""

import re
from functools import cache

from hearth.offers.cars import geo
from hearth.offers.homes.contracts import Place

STATES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}
_NAME = r"[A-Za-z][A-Za-z .'-]{0,38}[A-Za-z.]"
_PLACE = re.compile(rf"(?:(?P<hood>{_NAME}),\s*)?(?P<city>{_NAME}),\s*(?P<state>[A-Za-z]{{2}})")


def parse_destination(text: str) -> Place:
    """A five-digit ZIP, "City, ST" or "Neighbourhood, City, ST"; ValueError otherwise."""
    value = " ".join(text.split())
    if re.fullmatch(r"[0-9]{5}", value):
        return Place(zip=value)
    match = _PLACE.fullmatch(value)
    if match is None or match["state"].upper() not in STATES:
        raise ValueError("use a ZIP, City, ST or Neighbourhood, City, ST")
    return Place(
        city=" ".join(match["city"].split()),
        state=match["state"].upper(),
        hood=" ".join(match["hood"].split()) if match["hood"] else None,
    )


def dashed(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def same_name(left: str | None, right: str | None) -> bool:
    return bool(left and right) and dashed(left or "") == dashed(right or "")


@cache
def _zip_point(zip_code: str) -> tuple[float, float] | None:
    # The car package's offline Census ZIP-area points (geo.py); shared, not copied.
    return geo._points().get(("", zip_code))


def miles_from_zip(
    zip_code: str, *, point: tuple[float, float] | None, row_zip: str | None
) -> float | None:
    """Straight-line miles from the asked ZIP's centre to a listing's point or ZIP centre."""
    origin = _zip_point(zip_code)
    target = point or (_zip_point(row_zip) if row_zip else None)
    if origin is None or target is None:
        return None
    return geo._distance(origin, target)


def _in_zip(
    asked: str, radius_mi: int | None, zip_code: str | None, point: tuple[float, float] | None
) -> bool | None:
    if radius_mi is None:
        return None if zip_code is None else zip_code == asked
    if zip_code == asked:
        return True
    miles = miles_from_zip(asked, point=point, row_zip=zip_code)
    return None if miles is None else miles <= radius_mi


def in_place(
    place: Place,
    radius_mi: int | None,
    *,
    zip_code: str | None,
    city: str | None,
    state: str | None,
    point: tuple[float, float] | None,
    in_area: bool | None,
) -> bool | None:
    """True, False, or None when the listing does not state enough to tell.

    A neighbourhood is settled only by the site's own data for the row (`in_area`): a
    neighbourhood page also lists nearby homes, and a city name does not tell them apart.
    """
    if place.zip is not None:
        return _in_zip(place.zip, radius_mi, zip_code, point)
    if state is not None and place.state is not None and state.upper() != place.state:
        return False
    if city is not None and not same_name(city, place.city):
        return False
    if place.hood is not None:
        if in_area is not None:
            return in_area  # the site's own data for the listing
        return True if zip_code is not None and zip_code in place.zips else None
    return None if city is None else True
