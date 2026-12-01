"""ClinicalTrials.gov v2 protocol measures and posted outcome tables."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import zip_longest
from typing import Any

from hearth.engine.adapters.official_text import flat


def _label(value: str) -> str:
    return flat(value.replace("_", " ")).lower()


def _limits(lower: str, upper: str) -> str:
    if lower and upper:
        return f"{lower} to {upper}"
    return f"lower limit {lower}" if lower else f"upper limit {upper}"


def _analysis(row: dict[str, Any], arms: dict[str, str]) -> str:
    # groupIds names the groups in this comparison, not the direction of the estimate.
    groups = ", ".join(arms.get(key, key) for key in row.get("groupIds", []))
    details = [
        " ".join(filter(None, (row.get("paramType", ""), row.get("paramValue", "")))).strip()
    ]
    if (lower := row.get("ciLowerLimit", "")) or row.get("ciUpperLimit"):
        percent = row.get("ciPctValue")
        sides = _label(row.get("ciNumSides", "")).replace(" ", "-")
        details.append(
            " ".join(
                filter(
                    None,
                    (
                        f"{percent}%" if percent else "",
                        sides,
                        "CI",
                        _limits(lower, row.get("ciUpperLimit", "")),
                    ),
                )
            )
        )
    if p := row.get("pValue"):
        details.append(f"p-value {p}")
    if method := row.get("statisticalMethod"):
        details.append(method)
    text = " · ".join(filter(None, details)) or flat(row.get("otherAnalysisDescription", ""))
    label = f"Analysis ({groups})" if groups else "Analysis"
    return f"{label}: {text}" if text else ""


def _posted_lines(row: dict[str, Any]) -> Iterator[str]:
    arms = {g["id"]: flat(g.get("title", "")) or g["id"] for g in row.get("groups", [])}
    head = " · ".join(filter(None, (flat(row["title"]), flat(row.get("timeFrame", "")))))
    yield f"Posted primary result: {head}"
    if kind := row.get("paramType"):
        yield f"Measure: {_label(kind)}"
    unit = flat(row.get("unitOfMeasure", ""))
    dispersion = flat(row.get("dispersionType", ""))
    for group in row.get("classes", []):
        for cat in group.get("categories", []):
            for cell in cat.get("measurements", []):
                arm = arms.get(cell["groupId"], cell["groupId"])
                labels = (flat(group.get("title", "")), flat(cat.get("title", "")), arm)
                value = (
                    " ".join(filter(None, (cell["value"], unit)))
                    if cell.get("value")
                    else "Value not reported"
                )
                if spread := cell.get("spread"):
                    value += f" ({dispersion or 'spread'} {spread})"
                if (lower := cell.get("lowerLimit", "")) or cell.get("upperLimit"):
                    limits = _limits(lower, cell.get("upperLimit", ""))
                    value += f" ({dispersion or 'interval'} {limits})"
                yield f"{' · '.join(filter(None, labels))}: {value}"
    for item in row.get("analyses", []):
        if text := _analysis(item, arms):
            yield text
    if status := row.get("reportingStatus"):
        yield f"Reporting status: {_label(status)}"


def _posted(row: dict[str, Any], budget: int) -> str:
    # Category and group labels repeat per cell. Stop expanding an oversized table early.
    lines: list[str] = []
    for line in _posted_lines(row):
        budget -= len(line) + 1
        if budget < 0:
            return ""
        lines.append(line)
    return "\n".join(lines)


def outcome_fields(protocol: dict[str, Any], results: dict[str, Any], budget: int) -> list[str]:
    planned = [
        "Primary outcome: "
        + " · ".join(filter(None, (flat(row["measure"]), flat(row.get("timeFrame", "")))))
        for row in protocol.get("primaryOutcomes", [])
    ]
    posted = [
        _posted(row, budget)
        for row in results.get("outcomeMeasures", [])
        if row.get("type") == "PRIMARY"
    ]
    notes = ("Protocol primary outcomes omitted", "Posted primary outcomes omitted")
    groups = (planned, posted)
    if all(posted) and sum(len(field) + 2 for group in groups for field in group) <= budget:
        return planned + posted

    # Preserve whole outcomes. Give each list a turn before either can fill the summary.
    budget -= sum(
        len(f"{note}: {len(group)}") + 2 for note, group in zip(notes, groups, strict=True) if group
    )
    kept: tuple[list[str], list[str]] = ([], [])
    for pair in zip_longest(planned, posted):
        for i, field in enumerate(pair):
            if field and len(field) + 2 <= budget:
                kept[i].append(field)
                budget -= len(field) + 2
    omissions = [
        f"{note}: {count}"
        for note, group, shown in zip(notes, groups, kept, strict=True)
        if (count := len(group) - len(shown))
    ]
    return [*kept[0], *kept[1], *omissions]
