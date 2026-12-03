"""Assemble only completed observations. A missing model year never ranks as zero."""

from statistics import median

from hearth.offers.cars.contracts import Batch, Claim
from hearth.offers.cars.problems.models import Component, Finding, Year


def year_row(year: int, batches: tuple[Batch, ...]) -> Year:
    claims = [c for b in batches for r in b.rows for c in r.claims]
    numbers = {c.field: c.value for c in claims if type(c.value) is int}
    matched = any(numbers.get(k) for k in ("model_year_verified", "unique_reports", "campaigns"))

    # The APIs return an empty array even for a misspelled model or a year it was never sold.
    # Retain a zero only if at least one official dataset independently identifies this model year.
    def number(key: str) -> int | None:
        return numbers.get(key) if matched else None

    refs = {c.field: c.refs[0] for c in claims}
    complaint_total = number("unique_reports")
    complaint_ref = refs.get("unique_reports")
    if complaint_total is None and number("overview_complaints") == 0:
        complaint_total, complaint_ref = 0, refs["overview_complaints"]
    recall_total, recall_ref = number("campaigns"), refs.get("campaigns")
    if recall_total is None:
        recall_total, recall_ref = number("overview_recalls"), refs.get("overview_recalls")

    complaint_conflict = (
        number("overview_complaints") is not None
        and number("overview_complaints") != number("total_records")
        and number("overview_complaints") != complaint_total
        and complaint_total is not None
    )
    recall_conflict = (
        number("overview_recalls") is not None
        and recall_total is not None
        and number("overview_recalls") != recall_total
    )

    def flagged_count(key: str) -> int | None:
        if recall_total == 0:
            return None if recall_conflict else 0
        return number(key)

    groups = [
        Component(
            name=c.qualifier,
            count=c.value,
            examples=tuple(
                e for e in claims if e.field == "example" and e.qualifier == c.qualifier
            ),
        )
        for c in claims
        if c.field == "component_count" and c.qualifier and type(c.value) is int
    ]
    return Year(
        year=year,
        complaints=complaint_total,
        complaint_source=complaint_ref,
        recall_source=recall_ref,
        records=number("total_records"),
        overview_complaints=number("overview_complaints"),
        overview_recalls=number("overview_recalls"),
        complaint_conflict=complaint_conflict,
        recall_conflict=recall_conflict,
        lookup_model=next((str(c.value) for c in claims if c.field == "lookup_model"), None),
        top=tuple(groups),
        crashes=0 if complaint_total == 0 else number("crashes"),
        fires=0 if complaint_total == 0 else number("fires"),
        injuries=0 if complaint_total == 0 else number("injuries"),
        deaths=0 if complaint_total == 0 else number("deaths"),
        recalls=recall_total,
        do_not_drive=flagged_count("do_not_drive"),
        park_outside=flagged_count("park_outside"),
        urgent=flagged_count("urgent"),
        campaigns=tuple(
            (c.qualifier, str(c.value))
            for c in claims
            if c.field == "campaign_component" and c.qualifier
        ),
        investigation_source=refs.get("investigations"),
        investigations=number("investigations"),
        communications=number("communications"),
        coverage=tuple(c for b in batches for c in b.coverage),
    )


def matching_campaigns(year: Year, group: Component | None) -> tuple[str, ...] | None:
    if year.recalls is None or (year.recalls > 0 and not year.campaigns) or not group:
        return None
    # Compare the complete published complaint label to the recall's root component.
    # A compound ODI group may not designate any single recall root unambiguously.
    matched = tuple(
        sorted(
            {
                number
                for number, component in year.campaigns
                if group.name.casefold()
                in {component.casefold(), component.split(":")[0].strip().casefold()}
            }
        )
    )
    return matched if matched or not year.recall_conflict else None


def findings(years: tuple[Year, ...]) -> tuple[float | None, tuple[int, ...], tuple[Finding, ...]]:
    ranked = [
        r
        for r in years
        if r.complaints is not None
        and not (r.complaint_conflict and (r.complaints == 0 or r.lookup_model))
    ]
    known = [r.complaints for r in ranked if r.complaints is not None]
    if not known:
        return None, (), ()
    # A partially observed span cannot supply the requested span median.
    middle = float(median(known)) if len(known) == len(years) else None
    lowest = min(known)
    fewest = tuple(r.year for r in ranked if r.complaints == lowest)
    flagged = []
    for r in ranked:
        group = r.top[0] if r.top else None
        high = r.complaints is not None and middle is not None and r.complaints > 2 * middle
        # A single report would always dominate itself. Use three reports for a majority signal.
        dominant = bool(
            group and r.complaints and group.count >= 3 and group.count * 2 > r.complaints
        )
        if high or dominant:
            flagged.append(
                Finding(
                    year=r.year,
                    above_twice_median=high,
                    dominant=dominant,
                    component=group,
                    matching_campaigns=matching_campaigns(r, group),
                )
            )
    return middle, fewest, tuple(flagged)


def source_notes(batches: tuple[Batch, ...]) -> tuple[Claim, ...]:
    return tuple(c for b in batches for r in b.rows for c in r.claims if c.field == "guide")
