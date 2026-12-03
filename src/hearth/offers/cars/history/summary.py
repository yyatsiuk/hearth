"""Project a bounded VIN/model report from the facts and auction providers' attributed claims."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from decimal import Decimal
from itertools import groupby
from zoneinfo import ZoneInfo

from hearth.offers.cars.analysis.evidence import identity as row_vin
from hearth.offers.cars.analysis.evidence import mileage_interval, uncertain_odometer
from hearth.offers.cars.contracts import Batch, Claim, Ref, Row
from hearth.offers.cars.history.display import _PACIFIC, _name
from hearth.offers.cars.official.common import claim

type Fields = dict[str, Claim]


def values(row: Row) -> Fields:
    return {c.field: c for c in row.claims}


def val(fields: Fields, name: str) -> str:
    if c := fields.get(name):
        if isinstance(c.value, Decimal):
            return format(c.value.normalize(), "f")
        return str(c.value)
    return ""


def line(field: str, text: str, basis: Iterable[Claim]) -> Claim:
    refs = tuple(dict.fromkeys(r for c in basis for r in c.refs))
    return Claim(field=field, value=text, unit=None, refs=refs)


def identity(row: Row) -> Claim:
    f = values(row)
    name = " ".join(filter(None, (val(f, k) for k in ("year", "make", "model"))))
    trim = val(f, "trim") or val(f, "series")
    plant = ", ".join(filter(None, (val(f, "plant_city"), val(f, "plant_country"))))
    fields = [name, trim, val(f, "body"), val(f, "engine_model"), val(f, "propulsion")]
    if size := val(f, "engine_l"):
        fields.append(size + " L")
    if cyl := val(f, "cylinders"):
        fields.append(cyl + " cyl")
    if plant:
        fields.append("plant " + plant)
    return line("identity", " · ".join(filter(None, fields)), row.claims)


def _flag(text: str, c: Claim) -> Claim:
    return line("red_flag", text, (c,))


@dataclass(frozen=True)
class _Reading:
    day: date
    bounds: tuple[Decimal, Decimal]
    observation: Claim


def _odometer_lines(rows: tuple[Row, ...], vin: str | None) -> list[Claim]:
    readings: list[_Reading] = []
    for row in rows:
        # These are individual provider cards/lots, before any cross-source merge.
        if not vin or row_vin(row, checksum=False) != vin or uncertain_odometer(row):
            continue
        fields = values(row)
        auction = "venue" in fields
        sale = fields.get("event_date") if past_auction(row) else None
        sale_day = date.fromisoformat(str(sale.value)) if sale else None
        if auction and not sale_day and val(fields, "auction_state") != "active":
            continue  # Reading an undated archived lot today does not date its mileage.
        for miles in row.claims:
            if miles.field != "miles" or (bounds := mileage_interval(miles)) is None:
                continue
            ref = miles.refs[0]
            day = sale_day or ref.read_at.astimezone(_PACIFIC).date()
            evidence = [miles, fields["vin"]]
            if sale:
                evidence.append(sale)
            details = [_name(ref.source) + " " + str(day), "auction date" if sale_day else "seen"]
            if miles.qualifier:
                details.append(miles.qualifier)
            note = line("odometer", f"{miles.value:,} mi ({', '.join(details)})", evidence)
            readings.append(_Reading(day, bounds, note))
    ordered = sorted(dict.fromkeys(readings), key=lambda r: r.day)
    if pair := _decrease(ordered):
        old, new = (r.observation for r in pair)
        drop = line("red_flag", f"Odometer decreased · {old.value} → {new.value}", (old, new))
        return [drop, *(r.observation for r in ordered if r not in pair)]
    return [r.observation for r in ordered]


def _decrease(ordered: list[_Reading]) -> tuple[_Reading, _Reading] | None:
    # Same-day readings have no established order. All their possible ranges must
    # support the decrease, even when the listing field and description disagree.
    prior_floor: _Reading | None = None
    for _, same_day in groupby(ordered, key=lambda r: r.day):
        group = tuple(same_day)
        ceiling = max(group, key=lambda r: r.bounds[1])
        if prior_floor and prior_floor.bounds[0] > ceiling.bounds[1]:
            return prior_floor, ceiling
        floor = min(group, key=lambda r: r.bounds[0])
        if not prior_floor or prior_floor.bounds[0] < floor.bounds[0]:
            prior_floor = floor
    return None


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


def vehicle_lines(rows: tuple[Row, ...], vin: str | None) -> list[Claim]:
    notes = _odometer_lines(rows, vin)
    for row in rows:
        f = values(row)
        for c in row.claims:
            if c.field == "title_label" and any(
                word in str(c.value).casefold()
                for word in (
                    "salvage",
                    "rebuilt",
                    "flood",
                    "lemon",
                    "junk",
                    "non-repairable",
                    "parts only",
                    "branded",
                )
            ):
                notes.append(_flag("Title brand: " + str(c.value), c))
            if c.field == "mileage_inconsistency_month":
                notes.append(
                    line("listing", "Publisher reports mileage inconsistency " + str(c.value), (c,))
                )
            if c.field == "reported_open_recalls":
                notes.append(_flag(f"Listing reports {c.value} open recalls", c))
        event = val(f, "event_date")
        venue = val(f, "venue")
        if past_auction(row):
            notes.append(_flag(f"Auction past: {venue} {event}".strip(), f["venue"]))
            notes.append(_auction(row, f, venue, event))
        fields: list[str] = []
        for key, label in (
            ("owners", "owners "),
            ("accident_label", ""),
            ("recall_label", "badge "),
            ("title_label", ""),
            ("service_records_label", ""),
            ("use_type", "use "),
        ):
            if key in f:
                fields.extend(label + str(c.value) for c in row.claims if c.field == key)
        if fields:
            notes.append(line("listing", " · ".join(fields), row.claims))
    return notes


def official_lines(batches: tuple[Batch, ...], limit: int) -> list[Claim]:
    notes = []
    for b in batches:
        records = tuple(c for r in b.rows for c in r.claims)
        f = {c.field: c for c in records}
        for cov in b.coverage:
            if (
                "/recalls/" in cov.url
                and cov.status in {"ok", "partial"}
                and cov.source_total is not None
                and cov.read_at is not None
            ):
                ref = Ref(
                    source=cov.source,
                    url=cov.url,
                    read_at=cov.read_at,
                    locator="model-year campaign count",
                )
                notes.append(
                    claim(
                        ref,
                        "recalls",
                        f"{cov.source_total} model-year campaigns · VIN repair status unknown",
                    )
                )
        if total := f.get("unique_reports"):
            components = sorted(
                (c for c in records if c.field == "component_count"),
                key=lambda c: (-int(c.value), c.qualifier or ""),
            )[: min(3, limit)]
            names = ", ".join(f"{c.qualifier} ({c.value})" for c in components)
            notes.append(
                line(
                    "complaints",
                    f"{total.value} reports for the model year" + (f" · {names}" if names else ""),
                    (total, *components),
                )
            )
        for key in ("investigations_count", "verified_actions_count"):
            if count := f.get(key):
                ids = list(dict.fromkeys(str(c.value) for c in records if c.field == "action_id"))
                source = "archive actions" if key == "verified_actions_count" else "on model page"
                stamp = count.qualifier or ""
                if "STALE" in stamp:
                    source += f" · {stamp}"
                notes.append(
                    line(
                        "investigations",
                        f"{count.value} {source}" + (" · " + ", ".join(ids[:limit]) if ids else ""),
                        (count,),
                    )
                )
        stars = [
            f"{c.field.removesuffix('_stars')} {c.value}/5"
            for c in records
            if c.field in {"overall_stars", "rollover_stars"}
        ]
        if stars:
            config = val(f, "body") + " " + val(f, "drivetrain")
            notes.append(line("crash", config.strip() + " · " + ", ".join(stars), records))
        notes.extend(fuel for row in b.rows if (fuel := _fuel(row)) is not None)
    # Use the overview badges when the corresponding detailed API provided no count.
    by_field = {
        c.field: c
        for b in batches
        for r in b.rows
        for c in r.claims
        if c.field in {"model_recalls", "model_complaints"}
    }
    if not any(c.field == "recalls" for c in notes) and (c := by_field.get("model_recalls")):
        notes.append(
            line("recalls", f"{c.value} model-year campaigns · VIN repair status unknown", (c,))
        )
    if not any(c.field == "complaints" for c in notes) and (c := by_field.get("model_complaints")):
        notes.append(
            line(
                "complaints", f"{c.value} reports for the model year · components unavailable", (c,)
            )
        )
    return notes


def _fuel(row: Row) -> Claim | None:
    fields = values(row)
    unit = "mpg" if "combined_mpg" in fields else "mpge"
    if f"combined_{unit}" not in fields:
        return None
    modes = tuple(f"{mode}_{unit}" for mode in ("city", "highway", "combined"))
    mpg = "/".join(val(fields, key) or "?" for key in modes)
    engine = val(fields, "engine_l")
    cylinders = val(fields, "cylinders")
    desc = " · ".join(
        part
        for part in (
            val(fields, "configuration") or "model configuration",
            " ".join(
                filter(
                    None, (engine + " L" if engine else "", cylinders + " cyl" if cylinders else "")
                )
            ),
            val(fields, "drivetrain")
            .replace("Front-Wheel Drive", "FWD")
            .replace("All-Wheel Drive", "AWD")
            .replace("Rear-Wheel Drive", "RWD"),
            val(fields, "transmission"),
        )
        if part
    )
    return line("fuel", f"{mpg} {unit.upper()} · {desc}", row.claims)


def _auction(row: Row, f: Fields, venue: str, event: str) -> Claim:
    parts = [venue, event]
    for key, label in (
        ("lot_id", "lot "),
        ("stock_id", "stock "),
        ("location", ""),
        ("title_label", "title "),
        ("primary_damage", "damage "),
        ("secondary_damage", "secondary "),
        ("auction_state", ""),
    ):
        if s := val(f, key):
            parts.append(label + s)
    if "damage" in f and "primary_damage" not in f:
        parts.append("damage " + val(f, "damage"))
    if "miles" in f:
        parts.append(f"{f['miles'].value:,} mi " + (f["miles"].qualifier or ""))
    for k, label in (
        ("sold_price_usd", "sold for"),
        ("final_bid_usd", "final bid"),
        ("high_bid_usd", "high bid"),
    ):
        if k in f:
            parts.append(f"{label} ${f[k].value:,}")
    if vis := val(f, "final_bid_visibility"):
        parts.append("final bid " + vis)
    return line("auction", " · ".join(p.strip() for p in parts if p), row.claims)
