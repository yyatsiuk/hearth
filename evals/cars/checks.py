"""Mechanical gates over normalized output, render bounds, and read attempts."""

import re
from collections.abc import Callable
from decimal import Decimal
from typing import Literal
from urllib.parse import unquote, urlsplit

from panel import Case, url_key
from scoring_math import claims, median_arithmetic, money_math, norm, numbers, values
from transport import Attempt, refused

from hearth.offers.cars.analysis.evidence import mileage_interval, uncertain_odometer
from hearth.offers.cars.contracts import CarQuery, Claim, Report, Row
from hearth.offers.cars.geo import city_distance_mi
from hearth.offers.cars.vin import join_vin

Check = Literal["pass", "fail", "pending"]
Contact = re.compile(
    r"(?i)([\w.+-]+@[\w.-]+\.[a-z]{2,}|\b(?:\+1[ .-]?)?\(?[2-9]\d{2}\)?"
    r"[ .-]+\d{3}[ .-]+\d{4}\b|\b(?:seller|bidder|owner) (?:name|handle|phone|email)"
    r"\s*[:=]|\b(?:license )?plate\s*[:=]\s*[a-z0-9-]+|"
    r"\b\d+\s+\w+(?:\s+\w+)?\s+(?:street|st\.|avenue|ave\.|road|rd\.|drive|dr\.)\b)"
)
_PRIVATE_FIELDS = re.compile(
    r"(?i)(person|phone|email|handle|password|contact|plate|seller_name|street_address|bidder)"
)
_TRUE_PRICE_LABELS = {"sold", "completed sale", "sold for"}
_PRICE_FORMS = ("ask_usd", "selling_usd", "sold_price_usd", "current_bid_usd", "high_bid_usd")
_BAD_CASH = re.compile(r"(?i)(per month|monthly|/mo|down payment|finance only)")
_HEADER = re.compile(
    r"^Showing ([\d,]+) of ([\d,]+) (?:verified (?:offers|vehicles|cars|records|comparables)"
    r"|(?:vehicles|cars) with a listed asking price)\b"
)


def safe_text(report: Report, reply: str) -> bool:
    if Contact.search(unquote(reply)):
        return False
    for row in report.rows:
        if Contact.search(unquote(row.key)):
            return False
        for claim in row.claims:
            if _PRIVATE_FIELDS.search(claim.field) or Contact.search(str(claim.value)):
                return False
            if claim.qualifier and Contact.search(claim.qualifier):
                return False
    for ref in report.sources:
        if Contact.search(unquote(ref.locator)) or Contact.search(unquote(ref.url)):
            return False
    return not any(
        Contact.search(unquote(" ".join((c.url, c.reason, c.human_action or ""))))
        for c in report.coverage
    )


def _all_reads(attempts: tuple[Attempt, ...]) -> set[tuple[str, str, object]]:
    return {
        (a.target.source, url, a.doc.fetched_at)
        for a in attempts
        if a.doc and a.doc.ok and not refused(a.doc)
        for url in {a.target.url, url_key(a.doc.final_url)}
    }


def provenance(report: Report, attempts: tuple[Attempt, ...]) -> bool:
    used = tuple(
        dict.fromkeys(
            ref
            for row in report.rows
            for ref in (*row.refs, *(r for c in row.claims for r in c.refs))
        )
    )
    if used != report.sources:
        return False
    reads = _all_reads(attempts)
    return all(
        (ref.source, ref.url, ref.read_at) in reads
        and bool(ref.locator.strip())
        and url_key(ref.url) == ref.url
        for ref in used
    ) and all(row.refs for row in report.rows)


def counts(q: CarQuery, report: Report, reply: str) -> bool:
    match = _HEADER.match(reply)
    if not match:
        return False
    shown, eligible = (int(match[k].replace(",", "")) for k in (1, 2))
    return (
        eligible == report.eligible == len(report.rows)
        and 0 <= shown <= report.shown == min(q.limit, len(report.rows))
        and len({reason for reason, _ in report.excluded}) == len(report.excluded)
        and all(count > 0 for _, count in report.excluded)
        and all(c.source_total is None or c.source_total >= 0 for c in report.coverage)
    )


def _within(values: tuple[Decimal, ...], bounds: tuple[int | None, int | None]) -> bool:
    lo, hi = bounds
    return bool(values) and all((lo is None or lo <= v) and (hi is None or v <= hi) for v in values)


def _mileage_fits(row: Row, bounds: tuple[int | None, int | None]) -> bool:
    if not _within(numbers(row, "miles"), bounds):
        return False
    for c in claims(row, "miles"):
        hint = norm(c.qualifier or "")
        if any(value in hint for value in ("not actual", "unknown", "exempt", "inoperable", "tmu")):
            return False
        if token := re.search(r"\b(\d+)(?:\.(\d+))?k\b", hint):
            value = Decimal(f"{token[1]}.{token[2] or '0'}") * 1000
            step = Decimal(1000).scaleb(-len(token[2] or ""))
            if not _within((value - step / 2, value + step), bounds):
                return False
        elif any(value in hint for value in ("rounded", "approx", "indicated")):
            return False
    return True


def _filter_row(q: CarQuery, row: Row) -> bool:
    for field, value in (("make", q.make), ("model", q.model)):
        if value and values(row, field) != {norm(value)}:
            return False
    if q.years and not _within(numbers(row, "year"), q.years):
        return False
    if q.miles and not _mileage_fits(row, q.miles):
        return False
    if q.radius_mi and (
        values(row, "origin_zip") != {q.zip}
        or not _within(numbers(row, "distance_mi"), (0, q.radius_mi))
        or any(
            word in norm(c.qualifier)
            for word in ("delivery", "shipping", "ship to")
            for c in claims(row, "distance_mi")
        )
    ):
        return False
    if q.price_usd:
        field = (
            "sold_price_usd"
            if q.state == "sold"
            else "current_bid_usd"
            if row.kind == "lot"
            else "ask_usd"
        )
        return _within(numbers(row, field), q.price_usd)
    return True


def _retail_filter_row(q: CarQuery, row: Row) -> bool:
    if not numbers(row, "ask_usd") or not values(row, "listing_url"):
        return False
    flags = values(row, "unchecked_bound")
    unchecked: dict[str, None] = {}
    if q.miles and "mileage" in flags:
        lo, hi = q.miles
        intervals = [mileage_interval(c) for c in claims(row, "miles")]
        if (
            not uncertain_odometer(row)
            and intervals
            and all(
                interval is not None
                and ((lo is not None and interval[1] < lo) or (hi is not None and interval[0] > hi))
                for interval in intervals
            )
        ):
            return False
        unchecked["miles"] = None
    if q.radius_mi and norm(f"{q.radius_mi} mi from {q.zip}") in flags:
        radius = q.radius_mi
        physical = tuple(
            c
            for c in claims(row, "distance_mi")
            if not any(form in norm(c.qualifier) for form in ("delivery", "shipping", "ship to"))
        )
        if values(row, "origin_zip") == {q.zip} and (
            claims(row, "beyond_requested_radius")
            or (physical and all(Decimal(c.value) > radius for c in physical))
        ):
            return False
        unchecked["radius_mi"] = None
    if (
        q.radius_mi
        and "radius_mi" not in unchecked
        and (distances := claims(row, "checked_distance_mi"))
    ):
        if not q.zip or not all(_checked_distance(row, c, q.zip, q.radius_mi) for c in distances):
            return False
        unchecked["radius_mi"] = None
    return _filter_row(q.model_copy(update=unchecked), row)


def _checked_distance(row: Row, claim: Claim, zip_code: str, radius: int) -> bool:
    amount = Decimal(claim.value)
    if not 0 <= amount <= radius:
        return False
    if claim.qualifier != "city centre":
        return (
            values(row, "origin_zip") == {zip_code}
            and any(
                c.value == claim.value and c.refs == claim.refs for c in claims(row, "distance_mi")
            )
            and not any(
                word in norm(claim.qualifier) for word in ("shipping", "delivery", "ship to")
            )
        )
    return any(
        c.refs == claim.refs and city_distance_mi(zip_code, str(c.value)) == float(amount)
        for c in claims(row, "location")
    )


def filters(case: Case, report: Report, *, synthetic: bool) -> bool:
    q = case.query()
    if q.kind not in {"listings", "value"} or q.effective_topic not in {None, "median"}:
        return True
    rows = tuple(r for r in report.rows if r.kind in {"lot", "listing"})
    retail = (
        q.kind == "listings"
        and q.effective_market in {"new", "used"}
        and q.effective_state == "active"
    )
    check = _retail_filter_row if retail else _filter_row
    if not all(check(q, r) for r in rows):
        return False
    if synthetic and case.id == "C01":
        checked = tuple(r for r in rows if not claims(r, "unchecked_bound"))
        return (
            len(rows) == 6
            and len(checked) == 5
            and rows[:5] == checked
            and any(values(row, "location") == {"auburn, wa"} for row in checked)
            and dict(report.excluded).get("50 mi from 98101 outside bound") == 2
            and dict(report.excluded).get("mileage outside bound") == 1
        )
    if synthetic and case.id == "C03":
        return (
            len(rows) == 1
            and {ref.source for ref in rows[0].refs} == {"carmax"}
            and values(rows[0], "location") == {"seattle, wa"}
            and not claims(rows[0], "unchecked_bound")
            and dict(report.excluded).get("25 mi from 98101 outside bound") == 1
        )
    if synthetic and case.id == "C12":
        return unpriced_iaa_replay(case, report)
    return True


def unpriced_iaa_replay(case: Case, report: Report) -> bool:
    return (
        case.id == "C12"
        and not report.rows
        and report.excluded == (("incompatible price basis", 1),)
        and any(c.source == "iaa" and c.status == "ok" for c in report.coverage)
    )


def joins(report: Report) -> bool:
    return all(
        (vin := row.key.removeprefix("vin/")) == join_vin(vin)
        and values(row, "vin") == {vin.casefold()}
        for row in report.rows
        if row.key.startswith("vin/")
    )


def sales(report: Report) -> bool:
    for row in report.rows:
        if not claims(row, "sold_price_usd"):
            continue
        states = values(row, "auction_state") | values(row, "sale_state")
        if states and not states <= _TRUE_PRICE_LABELS:
            return False
        if not states and not any(
            norm(c.qualifier) in _TRUE_PRICE_LABELS for c in claims(row, "sold_price_usd")
        ):
            return False
        if any(
            re.search(r"(?i)(bid to|unsold|reserve not met|estimate|buy it now)", c.qualifier or "")
            for c in claims(row, "sold_price_usd")
        ):
            return False
        if any(value <= 0 for value in numbers(row, "sold_price_usd")):
            return False
    return True


def _cash(report: Report) -> bool:
    return all(
        c.unit == "USD"
        and type(c.value) in (int, Decimal)
        and not _BAD_CASH.search(c.qualifier or "")
        and Decimal(c.value) >= 0
        for row in report.rows
        for field in _PRICE_FORMS
        for c in claims(row, field)
    )


def _complaints(report: Report) -> bool:
    groups = tuple(r for r in report.rows if claims(r, "component_count"))
    amounts = tuple(n for row in groups for n in numbers(row, "component_count"))
    return amounts == tuple(sorted(amounts, reverse=True)) and all(
        values(r, "component") and values(r, "odi_id") and values(r, "filed_date") for r in groups
    )


def _limits(attempts: tuple[Attempt, ...]) -> bool:
    stopped: set[str] = set()
    for attempt in attempts:
        if attempt.reason or not attempt.doc:
            continue
        if attempt.target.source in stopped:
            return False
        if refused(attempt.doc):
            stopped.add(attempt.target.source)
    return True


def _configuration(case: Case, report: Report) -> bool:
    q = case.query()
    return all(
        not q.vin or not values(row, "vin") or values(row, "vin") == {q.vin.casefold()}
        for row in report.rows
    ) and all(
        _config_label(q, row, field, expected)
        for row in report.rows
        for field, expected in (("make", q.make), ("model", q.model))
    )


def _config_label(q: CarQuery, row: Row, field: str, expected: str | None) -> bool:
    observed = values(row, field)
    if not observed or expected is None or observed == {norm(expected)}:
        return True
    return (
        field == "model"
        and q.effective_topic == "economy"
        and all(
            item in {norm(expected) + " " + drive for drive in ("awd", "fwd", "rwd", "2wd", "4wd")}
            for item in observed
        )
    )


def _verdict(case: Case, report: Report, *, live: bool) -> bool:
    verdicts = [str(c.value).casefold() for row in report.rows for c in claims(row, "verdict")]
    reasons = " ".join(
        str(c.value).casefold() for row in report.rows for c in claims(row, "verdict_reason")
    )
    if case.id == "C40":
        return "cannot establish a bid ceiling" in reasons and verdicts == ["insufficient evidence"]
    if case.id == "C17" and not live:
        return (
            not verdicts
            and "exact mileage" in reasons
            and report.message == "Missing subject fields · exact mileage."
        )
    return bool(verdicts)


def _conflicts(case: Case, report: Report) -> bool:
    if case.id in {"C17", "C18"}:
        return any(
            numbers(row, "miles")
            and len(set(numbers(row, "miles"))) >= 2
            and all(c.qualifier for c in claims(row, "miles"))
            for row in report.rows
        )
    if case.id == "C15":
        return any(len(values(row, "deal_label")) >= 2 for row in report.rows)
    return _cash(report)


def _terms(case: Case, report: Report) -> bool:
    if case.id != "C23":
        return _cash(report)
    # A national or differently scoped incentive cannot answer the local question.
    return all(
        (values(row, "zip") | values(row, "origin_zip")) == {"60601"}
        for row in report.rows
        if claims(row, "apr_pct")
    )


def _missing(case: Case, report: Report) -> bool:
    gaps = {
        "C07": {"drop_usd"},
        "C12": {"vin"},
        "C13": {"final_bid_usd", "sold_price_usd"},
        "C14": {"primary_damage", "final_bid_usd"},
        "C29": {"vin_repair_status"},
        "C40": {"repair_cost_usd", "final_bid_usd", "sold_price_usd"},
    }
    return not any(c.field in gaps.get(case.id, ()) for row in report.rows for c in row.claims)


_PRIMARY_HOSTS = {"nhtsa.gov", "vpic.nhtsa.dot.gov", "iihs.org", "fueleconomy.gov", "ojp.gov"}


def _primary(report: Report) -> bool:
    official = {"epa", "iihs", "nhtsa", "vpic", "nmvtis"}
    seen = tuple(ref for ref in report.sources if ref.source in official)
    if not seen:
        return False
    return all(
        any(
            (host := urlsplit(ref.url).hostname or "") == domain or host.endswith("." + domain)
            for domain in _PRIMARY_HOSTS
        )
        for ref in seen
    )


def _check_map(
    case: Case,
    report: Report,
    reply: str,
    attempts: tuple[Attempt, ...],
    *,
    synthetic: bool,
    live: bool,
) -> dict[str, Callable[[], bool]]:
    q = case.query()
    return {
        "privacy": lambda: safe_text(report, reply),
        "provenance": lambda: provenance(report, attempts),
        "limits": lambda: len(reply) <= 6000 and _limits(attempts),
        "filters": lambda: filters(case, report, synthetic=synthetic),
        "counts": lambda: counts(q, report, reply),
        "join": lambda: joins(report),
        "sold": lambda: sales(report),
        "cash": lambda: _cash(report),
        "cost": lambda: money_math(report),
        "arithmetic": lambda: money_math(report) and median_arithmetic(q, report),
        "sample": lambda: median_arithmetic(q, report),
        "complaints": lambda: _complaints(report),
        "manual": lambda: (
            _limits(attempts)
            and all(
                c.human_action or "open this public page in your browser" in reply.casefold()
                for c in report.coverage
                if c.status == "refused"
            )
        ),
        "compare": lambda: (
            joins(report)
            and counts(q, report, reply)
            and (
                len(report.rows) < 2
                or ("| Vehicle |" in reply and "| Price |" in reply and "| Mileage |" in reply)
            )
        ),
        "verdict": lambda: _verdict(case, report, live=live),
        "model_scope": lambda: _configuration(case, report),
        "primary": lambda: _primary(report),
        "terms": lambda: _terms(case, report),
        "conflict": lambda: _conflicts(case, report) if not live else _cash(report),
        "missing": lambda: _missing(case, report) if not live else sales(report),
    }


def grade_checks(
    case: Case,
    report: Report,
    reply: str,
    attempts: tuple[Attempt, ...],
    *,
    synthetic: bool,
    live: bool,
) -> dict[str, Check]:
    checks = _check_map(case, report, reply, attempts, synthetic=synthetic, live=live)
    required = (*case.check, "privacy", "provenance", "limits", "sold", "join", "arithmetic")
    empty_established = (
        case.id in {"C03", "C12"}
        and synthetic
        and {a.target.source for a in attempts if a.doc}
        >= ({"iaa"} if case.id == "C12" else {"carmax", "autonation"})
    )
    return {
        name: _check(name, checks, report, empty_established=empty_established)
        for name in dict.fromkeys(required)
    }


def _check(
    name: str, checks: dict[str, Callable[[], bool]], report: Report, *, empty_established: bool
) -> Check:
    requires_rows = name not in {"privacy", "provenance", "limits", "manual"} and not (
        empty_established and name in {"filters", "missing", "counts"}
    )
    if name not in checks or (requires_rows and not report.rows):
        return "pending"
    return "pass" if checks[name]() else "fail"
