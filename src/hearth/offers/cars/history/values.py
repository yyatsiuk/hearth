"""Fields and dated auction facts used by car history readers."""

from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from zoneinfo import ZoneInfo

from hearth.offers.cars.contracts import Claim, Row

_PACIFIC = ZoneInfo("America/Los_Angeles")

type Fields = dict[str, Claim]


def values(row: Row) -> Fields:
    return {c.field: c for c in row.claims}


def val(fields: Fields, name: str) -> str:
    if c := fields.get(name):
        if isinstance(c.value, Decimal):
            return format(c.value.normalize(), "f")
        return str(c.value)
    return ""


_US_ZONES = {"PT": "Los_Angeles", "MT": "Denver", "CT": "Chicago", "ET": "New_York"}
_OFFSETS = {
    "PST": -8,
    "PDT": -7,
    "MST": -7,
    "MDT": -6,
    "CST": -6,
    "CDT": -5,
    "EST": -5,
    "EDT": -4,
    "GMT": 0,
    "UTC": 0,
}


def _occurred(event: Claim, time: str) -> bool:
    day = date.fromisoformat(str(event.value))
    read_at = event.refs[0].read_at
    if not time:
        return day <= read_at.astimezone(_PACIFIC).date()
    clock, _, abbr = time.upper().rpartition(" ")
    zone: tzinfo
    if abbr in _OFFSETS:
        zone = timezone(timedelta(hours=_OFFSETS[abbr]))
    elif abbr in _US_ZONES:
        zone = ZoneInfo("America/" + _US_ZONES[abbr])
    else:
        return day < read_at.astimezone(_PACIFIC).date()
    clock = clock.replace(" ", "")
    fmt = "%I:%M%p" if clock.endswith(("AM", "PM")) else "%H:%M"
    try:
        at = datetime.strptime(clock, fmt).time()
    except ValueError:
        return False
    return datetime.combine(day, at, zone) <= read_at


def past_auction(row: Row) -> bool:
    fields = values(row)
    if (event := fields.get("event_date")) and not _occurred(event, val(fields, "event_time")):
        return False
    return bool(
        val(fields, "venue")
        and (val(fields, "auction_state") in {"ended", "sold"} or "sold_price_usd" in fields)
    )
