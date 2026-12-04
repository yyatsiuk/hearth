"""Every recall campaign of one model year in one table, with counts that agree."""

from hashlib import blake2s

from hearth.offers.cars.contracts import CarQuery, Report, Row
from hearth.offers.cars.render_text import _text
from hearth.output.reply_text import _delimiters
from hearth.text.text_cut import sentence_cut
from hearth.tools.caller import words

# A model year has few campaigns. A VIN check listed 5 of 6 under the five-record default and
# counted its VIN decode as a seventh record (2026-11-26), so every campaign is listed up to this.
SHOWN = 25
_CELLS = 90  # the campaign, date, component and flag cells of one table row
_FIXED = 1000  # title, count, delimiters and source lines


def campaigns(report: Report) -> tuple[Row, ...]:
    return tuple(r for r in report.rows if any(c.field == "campaign_id" for c in r.claims))


def _title(row: Row, q: CarQuery) -> str:
    first = {c.field: str(c.value) for c in row.claims}
    parts = (
        str(q.years[0]) if q.years and q.years[0] else first.get("year"),
        q.make or first.get("make", "").title(),
        q.model or first.get("model", "").upper(),
    )
    return " ".join(filter(None, parts))


def _count(report: Report, found: int) -> str:
    listed = [c.source_total for c in report.coverage if c.source == "nhtsa" and c.source_total]
    total = max(listed, default=found)
    # The same words as a car_check's history line ("6 model-year campaigns").
    line = (
        f"{found} model-year campaigns"
        if total <= found
        else f"{found} of the {total} model-year campaigns NHTSA lists; its answer details these"
    )
    if found > SHOWN:
        line += f" · the {SHOWN} newest are shown" + words("", "; --json has all")
    return line


def _cells(row: Row, summary: int) -> str:
    fields = {c.field: str(c.value) for c in row.claims}
    component = " / ".join(part.strip().capitalize() for part in fields["component"].split(":"))
    urgent = ", ".join(
        label
        for field, label in (("do_not_drive", "Do not drive"), ("park_outside", "Park outside"))
        if fields.get(field) == "yes"
    )
    values = (
        fields["campaign_id"],
        fields.get("event_date", "—"),
        component,
        urgent or "—",
        sentence_cut(fields.get("campaign_summary", "—"), summary),
    )
    return "| " + " | ".join(_text(value).replace("|", r"\|") for value in values) + " |"


def _date(row: Row) -> str:
    return next((str(c.value) for c in row.claims if c.field == "event_date"), "")


def render_recalls(report: Report, q: CarQuery, *, max_chars: int) -> str:
    found = sorted(campaigns(report), key=_date, reverse=True)
    shown = found[:SHOWN]
    # Each campaign keeps a one-line summary; a long list shortens them to fit the budget.
    summary = max(80, min(280, (max_chars - _FIXED) // len(shown) - _CELLS))
    table = [
        "| Campaign | Date | Component | Urgent flag | Summary |",
        "|---|---|---|---|---|",
        *(_cells(row, summary) for row in shown),
    ]
    official = dict.fromkeys(ref.url for ref in report.sources if ref.source != "vpic")
    decoded = dict.fromkeys(ref.url for ref in report.sources if ref.source == "vpic")
    if official:
        table += (
            "",
            "VIN repair status unknown. " + " · ".join(f"[NHTSA](<{u}>)" for u in official),
        )
    if q.vin and decoded:
        table.append(f"VIN {q.vin} decoded by vPIC: " + " · ".join(f"<{u}>" for u in decoded))
    body = "\n".join(table)
    token = blake2s(body.encode(), digest_size=16).hexdigest()
    opening, closing = _delimiters("car source observations", token)
    title = f"**{_text(_title(shown[0], q))} · NHTSA recalls**"
    return "\n".join((title, _count(report, len(found)), opening, body, closing))
