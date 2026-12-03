"""A neighbourhood asked of sites that cannot all search one.

On 2026-11-26 one "Neighbourhood, City, ST" search reached Zumper only: Redfin needs a ZIP,
Zillow's neighbourhood address landed on another town, HotPads answered 404 and Rent. gave its
city page.
Now a site whose neighbourhood page is missing reads its city page instead, Redfin reads the
ZIP most of the neighbourhood's listings state, and a row from those pages counts as inside
only when its own neighbourhood (Zumper names one) or that ZIP places it there.
"""

from collections import Counter

from hearth.offers.cars.contracts import Row
from hearth.offers.homes.contracts import HomeQuery, Place

# Zumper names each listing's neighbourhood itself; other sites' area flags describe the page.
_OWN_AREA = frozenset({"zumper"})


def city_query(q: HomeQuery) -> HomeQuery:
    return q.model_copy(update={"place": Place(city=q.place.city, state=q.place.state)})


def zip_query(q: HomeQuery, zip_code: str) -> HomeQuery:
    return q.model_copy(update={"place": Place(zip=zip_code)})


def strip_area(rows: tuple[Row, ...]) -> tuple[Row, ...]:
    """Rows of a city or ZIP page keep only a neighbourhood the listing itself names."""
    return tuple(
        row
        if row.refs[0].source in _OWN_AREA
        else row.model_copy(update={"claims": tuple(c for c in row.claims if c.field != "in_area")})
        for row in rows
    )


def main_zip(rows: list[Row]) -> str | None:
    """The ZIP that holds most of the listings the sites place in the neighbourhood, when
    it holds at least half of them."""
    zips: Counter[str] = Counter()
    for row in rows:
        values = {c.field: c.value for c in row.claims}
        if values.get("in_area") is True and isinstance(values.get("zip"), str):
            zips[str(values["zip"])] += 1
    if not zips:
        return None
    found, count = zips.most_common(1)[0]
    return found if count * 2 >= sum(zips.values()) else None


def with_zip(q: HomeQuery, zip_code: str | None) -> HomeQuery:
    if zip_code is None:
        return q
    return q.model_copy(update={"place": q.place.model_copy(update={"zips": (zip_code,)})})
