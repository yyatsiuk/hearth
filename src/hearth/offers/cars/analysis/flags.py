"""Flag title, odometer and explicitly matched salvage history evidence."""

import re
from datetime import date
from zoneinfo import ZoneInfo

from hearth.offers.cars.contracts import Claim, Row

from .evidence import claims, identity, mileage_interval, refs, sourced, uncertain_odometer

_TITLE_RISK = re.compile(
    r"\b(?:salvage|rebuilt|flood|branded|lemon|junk|total loss|parts only)\b", re.I
)
_SALVAGE = frozenset(
    {
        "copart",
        "iaa",
        "bidcars",
        "autoauctionhistory",
        "statvin",
        "bidfax",
        "bidhistory",
        "salvagesale",
        "salvagebid",
        "abetter",
    }
)


def _mileage_flags(subject: Row) -> tuple[Claim, ...]:
    readings = claims(subject, "miles")
    intervals = [area for claim in readings if (area := mileage_interval(claim)) is not None]
    if intervals and max(lo for lo, _ in intervals) > min(hi for _, hi in intervals):
        return (
            sourced(
                "red_flag",
                "Mileage conflict",
                tuple(dict.fromkeys(r for c in readings for r in c.refs)),
            ),
        )
    if uncertain_odometer(subject):
        return (sourced("red_flag", "Odometer reading qualified by source", refs((subject,))),)
    return ()


def _listed_days(subject: Row) -> tuple[Claim, ...]:
    if claims(subject, "days_listed"):
        return ()
    result = []
    for observation in claims(subject, "listed_on"):
        try:
            listed = date.fromisoformat(str(observation.value))
        except ValueError:
            continue
        read = observation.refs[0].read_at.astimezone(ZoneInfo("America/Los_Angeles")).date()
        if read >= listed:
            result.append(
                Claim(
                    field="days_listed",
                    value=(read - listed).days,
                    unit="days",
                    refs=observation.refs,
                    qualifier="read date minus listing date",
                )
            )
    return tuple(result)


def red_flags(subject: Row, rows: tuple[Row, ...]) -> Row:
    vin = identity(subject)
    branded = tuple(
        sourced("red_flag", f"Title · {c.value}", c.refs)
        for c in claims(subject, "title_label")
        if _TITLE_RISK.search(str(c.value))
    )
    past = tuple(
        sourced("red_flag", "Salvage-auction appearance", refs((row,)))
        for row in rows
        if vin is not None
        and identity(row) == vin
        and claims(row, "event_date")
        and claims(row, "lot_id")
        and any(ref.source in _SALVAGE for ref in row.refs)
    )
    return subject.model_copy(
        update={
            "claims": (
                *subject.claims,
                *branded,
                *_mileage_flags(subject),
                *past,
                *_listed_days(subject),
            )
        }
    )
