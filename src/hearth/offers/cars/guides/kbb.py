"""KBB's dated model guide. A table cell belongs to its period or trim and column."""

import re
from collections.abc import Iterator
from decimal import Decimal
from itertools import groupby

from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Ref, Row
from hearth.offers.cars.guides._evidence import at, batch, claim, model_claims, other_vehicle

_COLUMNS = {
    "resale value": "resale_usd",
    "resale": "resale_usd",
    "trade-in value": "trade_in_usd",
    "trade in value": "trade_in_usd",
    "trade-in": "trade_in_usd",
    "private party value": "private_party_usd",
    "private party": "private_party_usd",
    "depreciation": "depreciation_usd",
    "annual depreciation": "depreciation_usd",
    "fair purchase price": "fair_purchase_usd",
    "fair market range": "fair_purchase_usd",
    "original msrp": "original_msrp_usd",
    "original sticker price": "original_msrp_usd",
}
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d{1,8})(?:\.\d{1,2})?"
_CASH = rf"(-?)\$\s*({_NUMBER})"
# Only publish recognized vehicle descriptors from free-form trim cells.
_TRIM_TOKEN = re.compile(
    r"(?:L|LE|SE|S|XLE|XSE|TRD|SR5?|SL|SV|LTZ?|LS|Z71|RS|SS|XL|XLT|ST|SEL|"
    r"EX|EX-L|LX|DX|Si|SX|GT|GLS|GLI|AWD|FWD|RWD|4WD|[2345]D|V[468]|"
    r"Base|Sport|Touring|Sportline|Grand|Limited|"
    r"Premium|Luxury|Edition|Special|Nightshade|Performance|Platinum|Preferred|"
    r"Sedan|Coupe|Hatchback|Wagon|Convertible|Cab|Pickup|Utility|Hybrid|Prime|Turbo|Plus)"
)
_REGION = re.compile(
    r"\b(National (?:avg\.?|average)|nationwide|Pacific Northwest|New England|Midwest|"
    r"Northeast|Southwest|Southeast|West Coast|East Coast)\b",
    re.I,
)


def _plain(line: str) -> str:
    line = re.sub(r"\[([^\]\n]+)\]\([^()\s]+\)", r"\1", line)
    return " ".join(line.replace("**", "").replace("__", "").strip(" *").split())


def _sections(ref: Ref, markdown: str) -> Iterator[tuple[str, list[str]]]:
    heading = ""
    lines: list[str] = []
    blocked_level = 0
    for line in markdown.splitlines():
        if match := re.fullmatch(r"(#{1,6})\s+(.+)", line.strip()):
            if lines:
                yield heading, lines
            heading, lines = _plain(match[2]), []
            level = len(match[1])
            if level <= blocked_level:
                blocked_level = 0
            if not blocked_level and (
                other_vehicle(ref, heading)
                or re.search(
                    r"related|similar|competitors|comparison|other vehicles|calculator",
                    heading,
                    re.I,
                )
            ):
                blocked_level = level
        elif not blocked_level:
            lines.append(line)
    if lines:
        yield heading, lines


def _scope(text: str, ref: Ref) -> tuple[Claim, ...] | None:
    conditions = set(re.findall(r"\b(excellent|very good|good|fair|poor) condition\b", text, re.I))
    conditions.update(
        re.findall(r"\bcondition\s*:\s*(excellent|very good|good|fair|poor)\b", text, re.I)
    )
    regions = set(_REGION.findall(text))
    zips = set(re.findall(r"\bZIP(?: code)?\s*[:#]?\s*(\d{5})\b", text, re.I))
    scopes = (("condition", conditions), ("region", regions), ("zip", zips))
    if any(len({v.casefold() for v in values}) > 1 for _, values in scopes):
        return None
    return tuple(claim(ref, name, min(values)) for name, values in scopes if values)


def _price(ref: Ref, field: str, cell: str, label: str) -> tuple[Claim, ...]:
    def dollars(sign: str, digits: str) -> Decimal:
        return Decimal(sign + digits.replace(",", ""))

    if money := re.fullmatch(_CASH, cell):
        return (claim(ref, field, dollars(*money.groups()), "USD", label),)
    interval = re.fullmatch(rf"(?:from )?{_CASH}\s*(?:[-\u2013\u2014]|to)\s*{_CASH}", cell, re.I)
    if interval:
        low, high = dollars(interval[1], interval[2]), dollars(interval[3], interval[4])
        if low <= high:
            base = field.removesuffix("_usd")
            return (
                claim(ref, f"{base}_low_usd", low, "USD", label),
                claim(ref, f"{base}_high_usd", high, "USD", label),
            )
    return ()


def _trim(value: str) -> bool:
    return (
        0 < len(value) <= 60
        and len(value.split()) <= 8
        and all(_TRIM_TOKEN.fullmatch(token) for token in value.split())
    )


def _trim_matches(query: str | None, label: str) -> bool:
    if not query:
        return True
    # KBB style cells append a body and number of doors to the trim.
    name = re.sub(
        r"\s+(Sedan|Coupe|Hatchback|Wagon|Convertible|Pickup|Utility) \dD$", "", label, flags=re.I
    )
    return query.casefold() in {name.casefold(), label.casefold()}


def _table_rows(lines: list[str]) -> Iterator[dict[str, str]]:
    for is_table, group in groupby(lines, lambda line: line.strip().startswith("|")):
        if not is_table:
            continue
        cells = (
            [_plain(c) for c in re.split(r"(?<!\\)\|", line.strip()[1:].removesuffix("|"))]
            for line in group
        )
        header = next(cells)
        rule = next(cells, None)
        if not rule or not all(re.fullmatch(r":?-+:?", part) for part in rule):
            continue
        if len({h.casefold() for h in header}) != len(header):
            continue
        for row in cells:
            if len(row) == len(header):
                yield dict(zip(header, row, strict=True))


def _cell_scope(
    q: CarQuery, ref: Ref, context: tuple[Claim, ...], columns: dict[str, str]
) -> tuple[Claim, ...] | None:
    scoped = {c.field: c for c in context}
    for key, field in (("make", "make"), ("model", "model"), ("model year", "year")):
        if key in columns and columns[key].casefold() != str(scoped[field].value).casefold():
            return None
    for key in ("vehicle", "make/model", "make and model"):
        if key in columns:
            full = " ".join(str(scoped[f].value) for f in ("year", "make", "model"))
            if columns[key].casefold() not in {full.casefold(), full.partition(" ")[2].casefold()}:
                return None
    for key, field, pattern in (
        ("condition", "condition", "excellent|very good|good|fair|poor"),
        ("region", "region", _REGION.pattern),
        ("zip", "zip", r"[0-9]{5}"),
        ("zip code", "zip", r"[0-9]{5}"),
    ):
        if key not in columns:
            continue
        value = columns[key]
        if not re.fullmatch(pattern, value, re.I):
            return None  # An unknown explicit scope cannot become a general quote.
        scoped[field] = claim(at(ref, f"guide table {key} column, {value}"), field, value)
    if q.zip and "zip" in scoped and scoped["zip"].value != q.zip:
        return None
    return tuple(scoped.values())


def _observed_row(
    q: CarQuery, ref: Ref, context: tuple[Claim, ...], cells: dict[str, str], *, annual: bool
) -> Row | None:
    columns = {k.casefold(): v for k, v in cells.items()}
    scoped = _cell_scope(q, ref, context, columns)
    if scoped is None:
        return None
    if annual:
        field, section = "valuation_period", "Annual Depreciation"
        label = next((columns[k] for k in ("year", "period", "date", "") if k in columns), "")
        trim = next((columns[k] for k in ("trim", "style", "body style") if k in columns), None)
        if trim is not None and _trim(trim) and _trim_matches(q.trim, trim):
            scoped = (*scoped, claim(at(ref, f"Annual Depreciation, trim {trim}"), "trim", trim))
        elif trim is not None or q.trim:
            return None
        if not re.fullmatch(r"Now|Current|(?:19|20)\d{2}", label, re.I):
            return None
    else:
        field, section = "trim", "Fair Purchase Price"
        label = next((columns[k] for k in ("style", "trim", "body style") if k in columns), "")
        if not _trim(label) or not _trim_matches(q.trim, label):
            return None
    dimension = ", ".join(
        str(c.value) for c in scoped if c.field in {"zip", "region", "condition", "trim"}
    )
    row_ref = at(ref, f"{section}, row {label}" + (f", {dimension}" if dimension else ""))
    prices: list[Claim] = []
    for header, cell in cells.items():
        name = re.sub(r"\s*\(national (?:avg\.?|average)\)$", "", header.casefold())
        if price_field := _COLUMNS.get(name.removeprefix("kbb ")):
            prices.extend(
                _price(at(ref, f"{row_ref.locator}, {header}"), price_field, cell, header)
            )
    if not prices:
        return None
    return Row(
        key=f"{ref.url.rstrip('/')}#{field}/{label}/{dimension}".rstrip("/"),
        kind="guide",
        refs=(row_ref,),
        claims=(*scoped, claim(row_ref, field, label), *prices),
    )


def _current_prose(ref: Ref, context: tuple[Claim, ...], lines: list[str]) -> Row | None:
    names = {c.field: str(c.value) for c in context}
    vehicle = re.escape(f"{names['year']} {names['make']} {names['model']}")
    # Require the named model as the grammatical subject of both clauses.
    trend = (
        rf"depreciated (?P<loss>[$]{_NUMBER}) (?:or |\()(?P<pct>\d+(?:\.\d+)?)%\)? "
        r"(?:in|over) the (?:last|past) (?P<years>\d{1,2}) years?,? and (?:has )?"
    )
    pattern = (
        rf"\b{vehicle} has (?:{trend})?(?:a )?current resale value of "
        rf"(?P<resale>[$]{_NUMBER})(?:\s+and (?:a )?trade[- ]in value of "
        rf"(?P<trade>[$]{_NUMBER}))?(?=\s*(?:[.;](?!\d)|$))"
    )
    for line in lines:
        if not (m := re.search(pattern, _plain(line), re.I)):
            continue
        source = at(ref, "current resale value, model guide summary")
        values = [
            claim(source, "valuation_period", "Now"),
            *_price(source, "resale_usd", m["resale"], "current resale value"),
        ]
        if m["trade"]:
            values.extend(_price(source, "trade_in_usd", m["trade"], "trade-in value"))
        if m["loss"]:
            values.extend(_price(source, "past_depreciation_usd", m["loss"], "has depreciated"))
            values.extend(
                (
                    claim(source, "past_depreciation_pct", Decimal(m["pct"]), "percent"),
                    claim(source, "depreciation_period_years", int(m["years"]), "count"),
                )
            )
        return Row(
            key=f"{ref.url.rstrip('/')}#model-summary/Now",
            kind="guide",
            refs=(source,),
            claims=(*context, *values),
        )
    return None


def _distinct(ref: Ref, rows: list[Row]) -> Batch:
    unique: dict[str, Row] = {}
    disputed = set()
    for row in rows:
        if row.key in unique and unique[row.key] != row:
            disputed.add(row.key)
        unique[row.key] = row
    usable = tuple(row for key, row in unique.items() if key not in disputed)
    if disputed:
        return batch(
            ref,
            usable,
            status="partial",
            reason="Conflicting guide observations for the same period or trim were withheld.",
        )
    return batch(ref, usable)


def kbb(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    subject = model_claims(ref, markdown)
    if not subject:
        return batch(ref, status="partial", reason="Model guide heading could not be verified.")
    rows: list[Row] = []
    summary: Row | None = None
    for heading, lines in _sections(ref, markdown):
        annual = "depreciation" in heading.casefold()
        purchase = bool(re.search(r"\b(pricing|fair purchase price|prices)\b", heading, re.I))
        if not (annual or purchase):
            continue
        # A trim-specific table owns its assumptions. Never borrow a ZIP from another heading.
        prose = " ".join([heading, *(line for line in lines if not line.lstrip().startswith("|"))])
        scope = _scope(prose, at(ref, "guide table assumptions"))
        if scope is None:
            continue
        context = (*subject, *scope)
        if q.zip and any(c.field == "zip" and c.value != q.zip for c in context):
            continue
        for cells in _table_rows(lines):
            if row := _observed_row(q, ref, context, cells, annual=annual):
                rows.append(row)
        if annual and not q.trim:
            summary = _current_prose(ref, context, lines) or summary
    if summary:
        observed = {
            (c.field, c.value)
            for row in rows
            if any(
                c.field == "valuation_period" and str(c.value).casefold() in {"now", "current"}
                for c in row.claims
            )
            for c in row.claims
        }
        if any((c.field, c.value) not in observed for c in summary.claims):
            rows.append(summary)
    # The current guide values are the answer for a current model-guide request.
    rows.sort(
        key=lambda r: (
            not any(
                c.field == "valuation_period" and str(c.value).casefold() in {"now", "current"}
                for c in r.claims
            )
        )
    )
    if not rows:
        return batch(
            ref, status="partial", reason="No labelled values for the requested model and trim."
        )
    return _distinct(ref, rows)
