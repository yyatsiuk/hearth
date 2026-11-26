"""Project a bounded VIN/model report from the facts and auction providers' attributed claims."""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

from hearth.cars.analysis.evidence import mileage_interval, uncertain_odometer
from hearth.cars.contracts import Batch, Claim, Ref, Row
from hearth.cars.official.common import claim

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


def _odometer_conflict(rows: tuple[Row, ...]) -> Claim | None:
    observations: list[tuple[date, Claim, tuple[Decimal, Decimal]]] = []
    for r in rows:
        if uncertain_odometer(r):
            continue
        f = values(r)
        readings = [
            (c, bounds)
            for c in r.claims
            if c.field == "miles" and (bounds := mileage_interval(c)) is not None
        ]
        if not readings:
            continue
        if max(bounds[0] for _, bounds in readings) > min(bounds[1] for _, bounds in readings):
            return line(
                "red_flag",
                "Conflicting odometers: "
                + " / ".join(f"{m.value:,} mi ({m.qualifier or 'reported'})" for m, _ in readings),
                (m for m, _ in readings),
            )
        event = val(f, "event_date")
        if not r.refs or ("venue" in f and not event):
            continue
        when = date.fromisoformat(event) if event else r.refs[0].read_at.date()
        observations.extend((when, m, bounds) for m, bounds in readings)
    for day, old, old_range in observations:
        for later, new, new_range in observations:
            if (
                later >= day
                and old.refs[0].source != new.refs[0].source
                and old_range[0] > new_range[1]
            ):
                return line(
                    "red_flag",
                    f"Odometer conflict: {old.value:,} mi ({day}) / {new.value:,} mi ({later})",
                    (old, new),
                )
    return None


def past_auction(row: Row) -> bool:
    fields = values(row)
    return bool(
        val(fields, "venue")
        and (val(fields, "auction_state") in {"ended", "sold"} or "sold_price_usd" in fields)
    )


def vehicle_lines(rows: tuple[Row, ...]) -> list[Claim]:
    notes: list[Claim] = []
    if conflict := _odometer_conflict(rows):
        notes.append(conflict)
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
                notes.append(_flag("Reported odometer inconsistency " + str(c.value), c))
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
        if "combined_mpg" in f or "combined_mpge" in f:
            unit = "mpg" if "combined_mpg" in f else "mpge"
            modes = (mode + "_" + unit for mode in ("city", "highway", "combined"))
            mpg = "/".join(val(f, k) or "?" for k in modes)
            desc = " ".join(
                filter(None, (val(f, "transmission"), val(f, "drivetrain"), val(f, "fuel")))
            )
            measure = "MPG" if unit == "mpg" else "MPGe"
            notes.append(
                line(
                    "fuel",
                    f"model configuration · {mpg} {measure} city/hwy/combined · {desc}",
                    records,
                )
            )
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
