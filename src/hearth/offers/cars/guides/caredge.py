"""Read CarEdge's published depreciation and cost scenarios from visible Markdown."""

import re
from collections.abc import Iterator
from decimal import Decimal
from urllib.parse import urlsplit

from hearth.offers.cars.contracts import Batch, CarQuery, Claim, Ref, Row
from hearth.offers.cars.guides._evidence import Unit, at, batch, claim, model_claims

_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_MONEY = rf"\$\s*(?P<amount>{_NUMBER})(?![\d,]|\.\d)"
# A prose amount ends the statement. A continuing unit or range changes the price basis.
_END = r"(?=[ \t]*(?:[.!?](?=\s|$)|\n|$))"
_USD = r"(?:[ \t]+USD)?"
_YEAR = r"(?P<age>\d{1,2}|five)[- ]years?\b"
_FIVE = r"(?:5|five)[- ]years?"
_COMPONENTS = {
    "total": "five_year_total_usd",
    "depreciation": "depreciation_usd",
    "insurance": "insurance_usd",
    "interest": "interest_usd",
    "financing interest": "interest_usd",
    "loan interest": "interest_usd",
    "fuel": "fuel_usd",
    "maintenance": "maintenance_usd",
    "maintenance and repairs": "maintenance_usd",
    "maintenance & repairs": "maintenance_usd",
}
_REJECT = re.compile(r"calculator|compare|comparison|versus|other models|related|similar", re.I)


def _number(s: str) -> Decimal:
    return Decimal(s.replace(",", ""))


def _age(s: str) -> int:
    return 5 if s.lower() == "five" else int(s)


def _section_label(heading: str, model: str, forecast: bool) -> str | None:
    # Raw headings can contain contact details. Cite only a recognized scenario label.
    if _REJECT.search(heading):
        return None
    root = (
        r"depreciation"
        if forecast
        else r"cost to own|cost of ownership|total cost of ownership|ownership|costs?"
        r"|insurance|financing|interest|fuel(?: costs?)?"
    )
    accepted = (
        r"(?:expected )?depreciation(?: chart| table| forecast| schedule)?|assumptions"
        if forecast
        else rf"{_FIVE} (?:ownership )?cost breakdown|(?:ownership )?assumptions"
    )
    match = (
        re.fullmatch(accepted, heading, re.I)
        or re.search(rf"\b{re.escape(model)}(?:['\u2019]s)?\s+(?:{root})\b", heading, re.I)
        or re.fullmatch(
            r"(?:cost (?:of ownership|to own)|depreciation) (?:of |for )?"
            rf"(?:a |the )?{re.escape(model)}",
            heading,
            re.I,
        )
    )
    return match[0] if match else None


def _sections(markdown: str, model: str, forecast: bool) -> Iterator[tuple[str, str]]:
    """Keep model text, chart and assumptions. Calculator subsections inherit its scope."""
    stack: list[tuple[int, bool]] = []
    section = "Model summary"
    lines: list[str] = []
    for raw in markdown.splitlines():
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", raw.strip()).replace("**", "")
        heading = re.fullmatch(r"(#{1,6})\s+(.+?)\s*#*", line)
        if heading:
            if lines:
                yield section, "\n".join(lines)
                lines = []
            level = len(heading[1])
            while stack and stack[-1][0] >= level:
                stack.pop()
            label = _section_label(heading[2], model, forecast)
            section = label or ""
            stack.append((level, bool(label) and all(x[1] for x in stack)))
        elif (not stack or stack[-1][1]) and line:
            # Ignore form inputs even when the form starts inside the last model paragraph.
            form = re.search(
                r"\b(?:enter your|"
                r"use (?:our|the) .{0,45}calculator|calculate your)\b|\bcalculator\s*:",
                line,
                re.I,
            )
            if form:
                lines.append(line[: form.start()])
                stack.append((7, False))
            else:
                lines.append(line)
    if lines:
        yield section, "\n".join(lines)


def _assumptions(ref: Ref, text: str, forecast: bool) -> Iterator[Claim]:
    patterns: tuple[tuple[str, str, Unit | None], ...] = (
        (
            "annual_miles",
            rf"(?P<v>{_NUMBER})\s*(?:mi|miles)(?: driven)?\s*"
            r"(?:/\s*(?:year|yr)|(?:a|per) year|annually)",
            "mi",
        ),
        ("condition", r"\b(?P<v>good|excellent|average|fair|poor) condition\b", None),
        (
            "baseline_usd",
            r"(?:selling price (?:of |when new (?:is )?)|(?:new|purchase) price[: ]+)"
            rf"\$\s*(?P<v>{_NUMBER}){_USD}(?: when new)?{_END}",
            "USD",
        ),
        ("credit", r"\b(?P<v>(?:good|excellent|average|fair|poor) credit)\b", None),
        ("down_payment_pct", rf"(?P<v>{_NUMBER})%\s+down\b", "percent"),
        (
            "driver_age_years",
            r"(?:driver (?:is |aged? )?(?P<v>\d{1,3}) years? old"
            r"|(?P<v2>\d{1,3})[- ]year[- ]old (?:driver|person))",
            "count",
        ),
    )
    for field, pattern, unit in patterns:
        scope = ref.locator.casefold()
        if "insurance" in scope and field not in {"driver_age_years", "credit"}:
            continue
        if re.search(r"financing|interest", scope) and field not in {"credit", "down_payment_pct"}:
            continue
        if "fuel" in scope and field != "annual_miles":
            continue
        if forecast and field in {"credit", "driver_age_years", "down_payment_pct"}:
            continue
        seen = {
            next(v for v in match.groups() if v is not None).casefold(): match
            for match in re.finditer(pattern, text, re.I)
        }
        # A choice of mileage, condition or financing inputs is not one model assumption.
        if len(seen) == 1:
            value, match = next(iter(seen.items()))
            yield claim(
                at(ref, f"{ref.locator} · {field}"),
                field,
                _number(value) if unit else value,
                unit,
                match[0],
            )


def _forecast_table(ref: Ref, text: str) -> Iterator[tuple[int, list[Claim]]]:
    headers: list[str] = []
    for line in text.splitlines():
        if not line.startswith("|"):
            headers = []
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if any(c.lower() in {"age", "years old", "vehicle age"} for c in cells):
            headers = [c.lower() for c in cells]
            continue
        if not headers or len(cells) != len(headers):
            continue
        values = dict(zip(headers, cells, strict=True))
        age = next((values[h] for h in ("age", "years old", "vehicle age") if h in values), "")
        if not (m := re.fullmatch(r"(\d{1,2})(?:[- ]years?(?: old)?)?", age, re.I)):
            continue
        years = int(m[1])
        row_ref = at(ref, f"{ref.locator} · age {years}")
        found: list[Claim] = []
        if money := re.fullmatch(_MONEY, values.get("resale value", "")):
            found.append(
                claim(
                    row_ref, "resale_usd", _number(money["amount"]), "USD", "Projected resale value"
                )
            )
        for header in ("depreciation", "depreciation (%)", "depreciation %"):
            if pct := re.fullmatch(r"(\d+(?:\.\d+)?)%", values.get(header, "")):
                found.append(
                    claim(
                        row_ref,
                        "depreciation_pct",
                        _number(pct[1]),
                        "percent",
                        "Projected depreciation",
                    )
                )
        if found:
            yield years, found


def _forecast(
    ref: Ref, model: str, sections: tuple[tuple[str, str], ...]
) -> dict[int, list[Claim]]:
    result: dict[int, list[Claim]] = {}
    for name, text in sections:
        part = at(ref, name)
        for age, claims in _forecast_table(part, text):
            result.setdefault(age, []).extend(claims)
        for line in text.splitlines():
            # Bind prose to its named vehicle so a nearby comparison cannot price this model.
            prefix = rf"(?:^|[.!?]\s+)(?:An? |The )?(?:new )?{re.escape(model)}\s+"
            dep = re.search(
                prefix + rf"(?:will|is expected to) depreciate\s+({_NUMBER})%\s+"
                rf"(?:after|over|in)\s+{_YEAR}",
                line,
                re.I,
            )
            if not dep:
                continue
            age = _age(dep["age"])
            claims = result.setdefault(age, [])
            claims.append(
                claim(part, "depreciation_pct", _number(dep[1]), "percent", dep[0].strip())
            )
            resale = re.match(
                rf"\s+and (?:have|has) an? (?:{_YEAR} )?resale value of {_MONEY}{_USD}{_END}",
                line[dep.end() :],
                re.I,
            )
            if resale and (resale["age"] is None or _age(resale["age"]) == age):
                claims.append(
                    claim(part, "resale_usd", _number(resale["amount"]), "USD", resale[0].strip())
                )
    return result


def _component_lines(text: str) -> Iterator[tuple[str, str]]:
    # The breakdown can have annual and five-year columns next to each other.
    amount_column: int | None = None
    previous = ""
    for line in text.splitlines():
        if line.startswith("|"):
            previous = ""
            cells = [c.strip() for c in line.strip("|").split("|")]
            if all(re.fullmatch(r"[-:]+", c) for c in cells):
                continue
            if not any("$" in c for c in cells):
                amount_column = next(
                    (
                        i
                        for i, c in enumerate(cells[1:], 1)
                        if re.fullmatch(
                            rf"(?:{_FIVE}(?: (?:ownership )?(?:cost|total))?|cost|amount|value)",
                            c,
                            re.I,
                        )
                    ),
                    None,
                )
            elif amount_column is not None and amount_column < len(cells):
                yield cells[0], cells[amount_column]
            continue
        amount_column = None
        clean = line.removeprefix("- ").strip()
        match = re.fullmatch(rf"([A-Za-z &]+?)\s*(?:[:\-]|\u2013)?\s*({_MONEY})", clean)
        if match:
            yield match[1].strip(), match[2]
        elif previous.lower() in _COMPONENTS and re.fullmatch(_MONEY, clean):
            yield previous, clean
        previous = clean.rstrip(":")


def _costs(ref: Ref, model: str, sections: tuple[tuple[str, str], ...]) -> dict[int, list[Claim]]:
    found: list[Claim] = []
    prose: list[Claim] = []
    subject = (
        r"(?:^|(?<=[.?!])\s+|\n)(?:the )?(?:(?:average|estimated|total) )?"
        rf"(?:cost to own|cost of owning) (?:an? |the )?(?:new )?{re.escape(model)}"
    )
    for name, text in sections:
        part = at(ref, name)
        totals = (
            rf"{subject} for {_FIVE} (?:is|averages)\s+{_MONEY}{_USD}{_END}",
            rf"{subject} is {_MONEY}{_USD} (?:after|for|over) {_FIVE}{_END}",
        )
        for pattern in totals:
            for total in re.finditer(pattern, text, re.I):
                prose.append(
                    claim(
                        part,
                        "five_year_total_usd",
                        _number(total["amount"]),
                        "USD",
                        total[0].strip(),
                    )
                )
        if not re.search(rf"{_FIVE} (?:ownership )?cost breakdown", name, re.I):
            continue
        header = re.search(rf"(?m)^{_MONEY}\s*\nTotal Cost for {_FIVE}\s*$", text, re.I)
        if header:
            found.append(
                claim(
                    at(part, f"{name} · Total Cost"),
                    "five_year_total_usd",
                    _number(header["amount"]),
                    "USD",
                    "Published cost-breakdown total",
                )
            )
        for label, token in _component_lines(text):
            field = _COMPONENTS.get(label.lower())
            if field and (money := re.fullmatch(_MONEY, token)):
                locator = f"{name} · {label}"
                found.append(
                    claim(at(part, locator), field, _number(money["amount"]), "USD", locator)
                )
    chart_totals = {c.value for c in found if c.field == "five_year_total_usd"}
    found.extend(
        c.model_copy(update={"field": "publisher_prose_total_usd"})
        if chart_totals and c.value not in chart_totals
        else c
        for c in prose
    )
    return {5: found} if found else {}


def _agreed(claims: list[Claim]) -> tuple[dict[str, Claim], set[str]]:
    """Keep every citation for agreement. Different values on one basis have no point estimate."""
    evidence: dict[str, Claim] = {}
    conflicts: set[str] = set()
    for current in claims:
        prior = evidence.get(current.field)
        if prior is None:
            evidence[current.field] = current
        elif prior.value != current.value:
            conflicts.add(current.field)
        else:
            refs = tuple(dict.fromkeys((*prior.refs, *current.refs)))
            evidence[current.field] = prior.model_copy(update={"refs": refs})
    for field in conflicts:
        del evidence[field]
    return evidence, conflicts


def caredge(q: CarQuery, ref: Ref, markdown: str) -> Batch:
    """Parse one of the two published model scenarios after the routing identity check."""
    identity = model_claims(ref, markdown)
    names = {c.field: str(c.value) for c in identity}
    if not (names.get("make") and names.get("model")):
        return batch(ref, status="empty", reason="CarEdge model identity missing")
    model = f"{names['make']} {names['model']}"
    kind = urlsplit(ref.url).path.rstrip("/").rsplit("/", 1)[-1]
    if kind not in {"depreciation", "costs"}:
        return batch(ref, status="unsupported", reason="Unknown CarEdge model scenario")
    forecast = kind == "depreciation"
    sections = tuple(_sections(markdown, model, forecast))
    periods = (_forecast if forecast else _costs)(ref, model, sections)
    if not periods:
        return batch(ref, status="empty", reason="No published CarEdge model projection found")
    assumptions = [c for n, s in sections for c in _assumptions(at(ref, n), s, forecast)]
    rows: list[Row] = []
    disputed: list[str] = []
    basis = "depreciation projection" if forecast else "cost of ownership"
    for years, observations in periods.items():
        period = at(
            ref,
            f"{model} · {years}-year {basis}",
        )
        evidence, conflicts = _agreed(observations + assumptions)
        if conflicts:
            disputed.append(f"{years}-year " + ", ".join(sorted(conflicts)))
        if not any(c.field in evidence for c in observations):
            continue
        rows.append(
            Row(
                key=f"caredge/{ref.url}#{years}-year",
                kind="guide",
                refs=(period,),
                claims=(
                    *identity,
                    claim(period, "age_years", years, "count", f"{years}-year model projection"),
                    *evidence.values(),
                ),
            )
        )
    if disputed:
        reason = "CarEdge reports conflicting values for " + "; ".join(disputed) + "."
        return batch(ref, tuple(rows), status="partial", reason=reason)
    if any(c.field == "publisher_prose_total_usd" for item in rows for c in item.claims):
        return batch(
            ref,
            tuple(rows),
            status="partial",
            reason="CarEdge's prose total differs from its displayed five-year breakdown.",
        )
    return batch(ref, tuple(rows))
