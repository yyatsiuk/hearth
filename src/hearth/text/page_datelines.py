"""Read marked page datelines and resolve more precise year-first dates."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from hearth.models import Document
from hearth.text.article_datelines import date_fields, marked_edges
from hearth.text.dates import EARLIEST_YEAR

if TYPE_CHECKING:
    from hearth.temporal import Period, StatedPeriod, _YearFirst


# A list item can explain somebody else's date. Only a clock, zone and closing punctuation
# may follow a complete dateline on this route.
_DATELINE_END = re.compile(
    r"(?:[, \t]+(?:at )?(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?: ?[AP]M)?)?"
    r"(?:\s*(?:UTC|GMT|Z|[ECMP][DS]T|CEST|CET|BST|JST|AEST|AEDT)(?:[+-]\d{2}:?\d{2})?|\s*[+-]\d{2}:?\d{2})?"
    r"[\s.)\]]*",
    re.I,
)


def year_first(year: str, month: str, day: str) -> re.Pattern[str]:
    # A year followed by a named month states a more precise date than the bare year.
    return re.compile(rf"{year}\s+{month}\.?(?:\s+{day}(?![:\d]))?(?!\w|[./-]\d)", re.I)


def _chronological(dates: dict[str, StatedPeriod]) -> bool:
    pub, rev = dates.get("Published"), dates.get("Updated")
    return not pub or not rev or (rev.period != pub.period and rev.period.last >= pub.period.first)


@dataclass(frozen=True, slots=True)
class PageDatelines:
    label: re.Pattern[str]
    ranges: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]
    dates: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]
    limits: tuple[int, int, re.Pattern[str]]
    calendar: Callable[[str], Period | None]
    span: Callable[[str, str], Period | None]
    stated: type[StatedPeriod]
    refined: type[_YearFirst]

    def labelled(
        self, line: str, *, complete: bool = False, established: bool = False
    ) -> StatedPeriod | None:
        if not (label := self.label.match(line)) or not label.lastgroup:
            return None
        kind = label.lastgroup.title()
        text = line[label.end() :]
        day_range, full_range, year_range = self.ranges
        year_first, date_token, year_token = self.dates
        match = (
            day_range.match(text)
            or full_range.match(text)
            or year_range.match(text)
            or year_first.match(text)
            or date_token.match(text)
            or year_token.match(text)
        )
        if not match or (complete and not _DATELINE_END.fullmatch(text[match.end() :])):
            return None
        if match.re is day_range:
            month, first, last, end_month, end_day, year = match.groups()
            period = self.span(
                f"{month} {first} {year}", f"{end_month or month} {end_day or last} {year}"
            )
        elif match.re in (full_range, year_range):
            period = self.span(match[1], match[2])
        else:
            period = self.calendar(match[0])
            if established and match.re is year_first and (year_period := self.calendar(text[:4])):
                if period:
                    return self.refined(kind, year_period, bounded=False, precise=period)
                period = year_period
            return self.stated(kind, period, bounded=False) if period else None
        return self.stated(kind, period, bounded=kind == "Effective") if period else None

    def opening(self, doc: Document) -> str:
        edge_chars, pdf_chars, page_break = self.limits
        if doc.content_type != "pdf":
            return doc.markdown[:edge_chars]
        if doc.meta.get("pdf_first_page", "1") != "1":
            return ""
        # Printed timetables often state the edition below the first table, before the next page.
        parts = page_break.split(doc.markdown[:pdf_chars], maxsplit=2)
        return parts[1] if len(parts) > 1 else parts[0]

    def with_marked_dates(
        self, doc: Document, dates: tuple[StatedPeriod, ...]
    ) -> tuple[StatedPeriod, ...]:
        found = {d.kind: d for d in dates}
        title, opening = doc.title or "", self.opening(doc)
        pdf = doc.content_type == "pdf"
        markdown = opening if pdf else doc.markdown
        candidates = {
            pos: stated
            for pos, line, head in marked_edges(title, markdown, opening, self.limits[0], pdf=pdf)
            if (stated := self.labelled(line, complete=True))
            and stated.kind not in found
            and (head or stated.kind != "Effective")
        }
        if not candidates:
            return dates
        seen: dict[str, set[Period]] = {}
        eligible: dict[str, StatedPeriod] = {}
        for pos, line, own in date_fields(title, markdown):
            if stated := candidates.get(pos) or self.labelled(line):
                seen.setdefault(stated.kind, set()).add(stated.period)
                if own and pos in candidates:
                    eligible[stated.kind] = stated
        for kind in ("Published", "Updated", "Effective"):
            if not (added := eligible.get(kind)) or len(seen[kind]) != 1:
                continue
            if kind != "Effective" and (
                added.period.first.year < EARLIEST_YEAR
                or added.period.first > doc.fetched_at.date() + timedelta(days=1)
            ):
                continue
            # Supplemental publication and revision dates cannot displace an established reading.
            if _chronological(found | {kind: added}):
                found[kind] = added
        return tuple(
            found[k]
            for k in ("Published", "Updated", "Effective", "Period", "Year ended")
            if k in found
        )

    def resolve(self, found: dict[str, StatedPeriod], today: date) -> tuple[StatedPeriod, ...]:
        precise = {
            key: self.stated(stated.kind, stated.precise, bounded=False)
            if isinstance(stated, self.refined)
            and (key == "Effective" or stated.precise.first <= today + timedelta(days=1))
            else stated
            for key, stated in found.items()
        }
        if not _chronological(precise):
            if _chronological(found):
                # Keep the established revision when refining publication would erase it.
                precise.update({key: found[key] for key in ("Published", "Updated")})
            else:
                del precise["Updated"]
        return tuple(
            precise[k] for k in ("Published", "Updated", "Effective", "Period") if k in precise
        )
