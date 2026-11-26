"""One dated table for scanning, with full per-dataset evidence retained in JSON."""

from collections import Counter
from datetime import date
from itertools import groupby
from zoneinfo import ZoneInfo

from hearth.cars.contracts import Coverage
from hearth.cars.problems.analysis import matching_campaigns
from hearth.cars.problems.models import Finding, ProblemReport, Year
from hearth.cars.render_text import _text

_PACIFIC = ZoneInfo("America/Los_Angeles")
_LABELS = {
    "carcomplaints": "CarComplaints",
    "repairpal": "RepairPal",
    "vpic": "NHTSA vPIC",
    "nhtsa": "NHTSA complaints",
    "nhtsa_campaigns": "NHTSA recalls",
    "nhtsa_investigation_release": "NHTSA investigations",
    "nhtsa_vehicle": "NHTSA vehicle search",
}
_CATALOG = "https://www.nhtsa.gov/nhtsa-datasets-and-apis"


def _date(c: Coverage) -> date | None:
    return c.read_at.astimezone(_PACIFIC).date() if c.read_at else None


def _number(n: int | None) -> str:
    return "—" if n is None else str(n)


def _ranges(years: tuple[int, ...]) -> str:
    chunks = []
    for _, items in groupby(enumerate(sorted(years)), key=lambda p: p[1] - p[0]):
        group = [v for _, v in items]
        chunks.append(str(group[0]) if len(group) == 1 else f"{group[0]}-{group[-1]}")
    return ", ".join(chunks)


def _component(name: str) -> str:
    return _text(name.title() if len(name) <= 45 else name[:44].title() + "…")


def _row(r: Year, finding: Finding | None, focus: int | None, day: date | None) -> str:
    year = f"**{r.year}**" if r.year == focus else str(r.year)
    if finding:
        year += ("↑" if finding.above_twice_median else "") + ("†" if finding.dominant else "")
    component = f"{_component(r.top[0].name)} ({r.top[0].count})" if r.top else "—"
    dates = {c.source: f" [{d}]" for c in r.coverage if (d := _date(c)) and d != day}
    incidents = "/".join(_number(v) for v in (r.crashes, r.fires, r.injuries, r.deaths))
    counts = f"{_number(r.complaints)} ({incidents})" + dates.get(
        r.complaint_source.source if r.complaint_source else "nhtsa", ""
    )
    recalls = f"{_number(r.recalls)} ({_number(r.urgent)})" + dates.get(
        r.recall_source.source if r.recall_source else "nhtsa_campaigns", ""
    )
    overview_date = dates.get("nhtsa_vehicle", "")
    if (r.complaint_conflict or r.complaints is None) and r.overview_complaints is not None:
        counts += f" ({r.overview_complaints} on NHTSA overview{overview_date})"
    if r.recall_conflict:
        recalls += f" ({r.overview_recalls} on NHTSA overview{overview_date})"
    inv = _number(r.investigations)
    if r.investigation_source:
        ref = r.investigation_source
        if ref.published_on:
            inv += f" [ZIP {ref.published_on}]"
        elif ref.read_at.astimezone(_PACIFIC).date() != day:
            inv += f" [{ref.read_at.astimezone(_PACIFIC).date()}]"
    inv += f" / {_number(r.communications)}{overview_date}"
    return f"|{year}|{counts}|{component}|{recalls}|{inv}|"


def _example(r: Year, found: Finding | None) -> str:
    if not r.top:
        return ""
    component = r.top[0]
    examples = [f"{c.value} ({c.refs[0].locator})" for c in component.examples]
    cases = ", ".join(examples) or "no specific owner symptom verified"
    matches = found.matching_campaigns if found else matching_campaigns(r, component)
    if matches is None:
        recall = (
            "no match in detailed campaigns (NHTSA totals differ)"
            if r.campaigns and r.recall_conflict
            else "recall comparison unavailable"
        )
    elif matches:
        recall = f"recall {matches[0]} lists that component"
    else:
        recall = "no recall lists that exact component"
    return f"{r.year} {_component(component.name)} · {cases}. {recall[0].upper()}{recall[1:]}."


def _notes(report: ProblemReport) -> str:
    notes = []
    for c in report.notes:
        ref = c.refs[0]
        label = _LABELS.get(ref.source, ref.source)
        notes.append(f"[{label}]({ref.url}) ({ref.read_at.astimezone(_PACIFIC).date()}) {c.value}")
    cover = (*report.coverage, *(c for y in report.years for c in y.coverage))
    problems = sorted(
        {
            f"{_LABELS.get(c.source, c.source)} {c.status}"
            for c in cover
            if c.status in {"paywall", "refused"}
        }
    )
    missing = [
        f"{_LABELS[c.source]} {status}"
        for c in report.coverage
        if c.source in {"carcomplaints", "repairpal"}
        and c.status not in {"ok", "refused", "paywall"}
        for status in ["page missing" if c.status == "not_found" else "no verified model figure"]
    ]
    return " · ".join([*notes, *problems, *missing])


def _unreached(report: ProblemReport) -> str:
    if not report.unreached:
        return ""
    return f"Not reached · {_ranges(report.unreached)} ({report.unreached_reason})."


def render_problems(report: ProblemReport) -> str:
    if not report.years:
        reason = _notes(report) or "NHTSA vPIC could not verify the selected vehicle."
        return " ".join(filter(None, ("No model-year comparison.", _unreached(report), reason)))
    days = Counter(d for r in report.years for c in r.coverage if (d := _date(c)))
    day = days.most_common(1)[0][0] if days else None
    title = f"**{_text(report.make or '')} {_text(report.model or '')}** · [NHTSA]({_CATALOG})"
    title += f" · read {day} PT" if day else ""
    title += ". — means unavailable. Urgent means do not drive or park outside."
    found = {f.year: f for f in report.findings}
    lines = [
        title,
        "",
        "|Year|Complaints (crash/fire/injured/dead)|Top component (reports)|"
        "Recalls (urgent)|Investigations / mfr comms|",
        "|---|---:|---|---:|---:|",
        *(_row(r, found.get(r.year), report.focus, day) for r in report.years),
        "",
    ]
    median = (
        f"↑ above twice the span median ({report.median:g})"
        if report.median is not None
        else "Span median unavailable (missing or disputed counts)"
    )
    line = f"{median}."
    if any(f.dominant for f in report.findings):
        line += " † One component group has a majority (at least 3 reports)."
    if report.fewest:
        lowest = next(r.complaints for r in report.years if r.year in report.fewest)
        line += f" Fewest on record {_ranges(report.fewest)} ({lowest})."
    else:
        line += " No years with verified complaint totals."
    lines.append(line)
    if unreached := _unreached(report):
        lines.append(unreached)
    observed = sorted(
        (r for r in report.years if r.complaints and r.top),
        key=lambda r: (r.year != report.focus, r.year not in found, -(r.complaints or 0), r.year),
    )
    examples = [
        _example(r, found.get(r.year)) for i, r in enumerate(observed) if i == 0 or r.year in found
    ]
    footer = [
        "Newer years have had less time to collect complaints. Counts are not rates "
        "because sales volumes are unavailable."
    ]
    if notes := _notes(report):
        footer.append(notes)
    if examples:
        lines.append(examples[0])
        more = ""
        for example in examples[1:]:
            candidate = " · ".join(x for x in (more, example) if x)
            if len("\n".join((*lines, candidate, *footer))) > 1800:
                break
            more = candidate
        if more:
            lines.append(more)
    lines.extend(footer)
    return "\n".join(lines)
