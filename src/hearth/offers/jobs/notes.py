"""The notes under a job reply: what a pay floor means and how a typed series was read."""

from collections.abc import Mapping, Sequence

from hearth.offers.jobs.contracts import JobQuery
from hearth.offers.jobs.pages import Found
from hearth.offers.jobs.pay import yearly_text
from hearth.offers.jobs.series import query_series


def _series(q: JobQuery, found: Mapping[str, Sequence[Found]]) -> str | None:
    code = query_series(q)
    if code is None:
        return None
    if any(f.rows for f in found.get("usajobs_api", ())):
        return f"{code} is read as a federal occupational series, not as a title word."
    return (
        f"{code} is matched in a posting's title, text or grade, not as a title word; "
        "USAJOBS lists no open announcement in that series."
    )


def notes(q: JobQuery, asked: JobQuery, found: Mapping[str, Sequence[Found]]) -> tuple[str, ...]:
    """`q` as typed; `asked` as matched (a typed series moved to the features)."""
    lines = []
    if asked != q and (series := _series(q, found)):
        lines.append(series)
    if "greenhouse" in found:
        lines.append(
            "A Greenhouse posting's pay is from its own description, else its own page, "
            "else a job site that lists it."
        )
    if q.min_pay is not None:
        lines.append(
            f"Pay floor {yearly_text(q.min_pay)} a year, met by the top of a stated range "
            "(hourly pay counts 2,080 hours a year); a range that starts below it says so "
            "and comes after the ranges that meet it whole."
        )
    return tuple(lines)
