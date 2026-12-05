"""Read dates that belong to the article, including labels marked as Markdown."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING

from hearth.text.dateline_context import credited_description, owned_edge_lines, record_opening
from hearth.text.dates import EARLIEST_YEAR, parse_when

if TYPE_CHECKING:
    from hearth.models import Document
    from hearth.temporal_periods import Period, StatedPeriod, _YearFirst

_RELATED = (
    r"(?:(?:related|recommended|latest|more|suggested) (?:articles|stories|posts|reading|news)"
    r"|read (?:also|next)|see also)"
)
_ABOUT = r"about this (?:page|article)"
_LINK = r"(?:[-*] )?\[[^\]\n]+\]\([^\n]+\)"
_BOUNDARY = re.compile(
    rf"^(?:(?P<marks>#{{1,6}})[ \t]+(?P<heading>[^\n]+)|(?P<link>{_LINK})"
    rf"|(?P<plain>{_RELATED}|{_ABOUT}))[ \t]*$",
    re.I | re.M,
)


def _section(boundary: re.Match[str], hidden: int, *, replies: bool = False) -> int:
    title = (boundary["heading"] or boundary["plain"] or "").strip(" *:")
    level = len(boundary["marks"] or "") or 7
    if hidden and level > hidden and not re.fullmatch(_ABOUT, title, re.I):
        return hidden
    if boundary["link"] or re.fullmatch(_LINK, title) or re.fullmatch(_RELATED, title, re.I):
        return level
    return level if replies and _REPLIES.fullmatch(title) else 0


def article_date_text(markdown: str) -> str:
    """A related section or a linked story's card can supply its own Published line.

    Leave it out through the next peer heading. An explicit 'About this page' footer
    belongs to the current article and can supply its dateline after the cards.
    """
    kept: list[str] = []
    start = hidden = 0
    for boundary in _BOUNDARY.finditer(markdown):
        level = _section(boundary, hidden)
        if level and not hidden:
            kept.append(markdown[start : boundary.start()])
        elif hidden and not level:
            start = boundary.start()
        hidden = level
    if not kept:
        return markdown
    if not hidden:
        kept.append(markdown[start:])
    return "\n".join(kept)


# Only the added Markdown route strips a list marker or emphasis around the label.
_BULLET = re.compile(r"^[-+*•][ \t]+")
_EMPHASIS = re.compile(r"^([*_]{1,3})([^*_]+?)\1")
_LINE = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_REPLIES = re.compile(
    r"(?:(?:(?:reader|user|\d+) )?comments?(?: \(\d+\))?|replies|reply (?:from|by|to) .+)", re.I
)


def _unmark(raw: str) -> tuple[str, bool]:
    line = raw.strip(" #\t\r\n")
    value = _EMPHASIS.sub(r"\2", _BULLET.sub("", line))
    return value, value != line


def date_fields(
    title: str, markdown: str, *, standalone_links: bool = True
) -> Iterator[tuple[int, str, bool]]:
    """Examples and quotations cannot date the article; other stories can only contradict it."""
    yield -1, _unmark(title)[0], True
    fence = ""
    hidden = 0
    for m in _LINE.finditer(markdown):
        raw = m[0].rstrip()
        mark = _FENCE.fullmatch(raw)
        if fence:
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
            continue
        if mark:
            fence = mark[1]
            continue
        if raw.startswith(("    ", "\t")) or raw.lstrip().startswith(">"):
            continue
        line = raw.lstrip()
        if boundary := _BOUNDARY.fullmatch(line):
            if standalone_links or not boundary["link"]:
                hidden = _section(boundary, hidden, replies=True)
        elif _REPLIES.fullmatch(line):
            hidden = 7
        yield m.start(), _unmark(raw)[0].strip(" *_").replace("**", ""), not hidden


_CONTROL_LINK = re.compile(r"^\[([^]\n]+)\]\(([^\s()]+)\)$")
_AUDIO = re.compile(r"Listen to (?:this |the )?article \d{1,3}:\d{2}", re.I)
_CITATION = re.compile(r"^\*\*Suggested citation for this article:\*\* ([^\n]+)$", re.M | re.I)


def _article_control(text: str, heading_end: int, doc: Document) -> re.Match[str] | None:
    """Only a corroborated writer credit or the article player identifies a byline link."""
    lines = list(_LINE.finditer(text, heading_end))
    for index, match in enumerate(lines[:3]):
        line = match[0]
        if link := _CONTROL_LINK.fullmatch(line):
            player = (
                link[1].lower().startswith("download ")
                and index + 1 < len(lines)
                and _AUDIO.fullmatch(lines[index + 1][0])
            )
            credited = index == 1 and credited_description(doc, lines[0][0], link[1])
            return match if credited or player else None
        if line.startswith(("#", "[", "-", ">", "`", "~", "*")):
            break
    return None


def page_date_text(doc: Document, opening_chars: int) -> str:
    opening = record_opening(doc, doc.markdown[:opening_chars])
    markdown = opening + doc.markdown[opening_chars:]
    heading = re.search(r"^# ([^\n]+)$", opening, re.M)
    title = (doc.title or "").casefold()
    if not heading or not re.fullmatch(
        re.escape(heading[1].casefold()) + r"(?:\s+[|\u2014\u2013-]\s+.+)?", title
    ):
        return article_date_text(markdown)
    if control := _article_control(opening, heading.end(), doc):
        markdown = markdown[: control.start()] + " " + markdown[control.end() :]
    # A publisher's suggested citation naming this article starts its own closing material.
    for citation in _CITATION.finditer(markdown, max(0, len(markdown) - opening_chars)):
        if heading[1].casefold() in citation[1].replace("**", "").casefold():
            return (
                article_date_text(markdown[: citation.start()])
                + "\n"
                + article_date_text(markdown[citation.start() :])
            )
    return article_date_text(markdown)


def marked_edges(
    title: str, markdown: str, opening: str, closing_chars: int, *, pdf: bool
) -> Iterator[tuple[int, str, bool]]:
    """Only complete marked lines within the original head and tail budgets can date a page."""
    head = list(_LINE.finditer(opening))
    tail = [] if pdf else list(_LINE.finditer(markdown, max(0, len(markdown) - closing_chars)))
    text, marked = _unmark(title)
    if marked:
        yield -1, text, True
    for opening_edge, lines in ((True, head if pdf else head[:15]), (False, tail[-16:])):
        for match in lines:
            text, marked = _unmark(match[0])
            if marked and (match.end() == len(markdown) or markdown[match.end()] == "\n"):
                yield match.start(), text, opening_edge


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

    def owned_fields(self, doc: Document) -> tuple[StatedPeriod, ...]:
        def corroborates(line: str, kind: str, key: str) -> bool:
            if not line or not (meta := parse_when(doc.meta.get(key, ""))):
                return False
            stated = self.labelled(line, complete=True)
            return bool(stated and stated.kind == kind and stated.period.label == meta.day)

        fields = owned_edge_lines(doc, self.limits[0], corroborates)
        if not fields:
            return ()
        # A history link can follow a containing book's link, but a quoted example
        # or code sample cannot supply the current record's publication date.
        return tuple(
            stated
            for pos, _, own in date_fields("", doc.markdown, standalone_links=False)
            if own and pos in fields and (stated := self.labelled(fields[pos], complete=True))
        )

    def byline_revision(self, doc: Document) -> Document:
        """Two dates in a byline can disambiguate the calendar day of a near-midnight revision."""
        if doc.content_type != "html" or r"\|" not in (opening := self.opening(doc)):
            return doc
        published = parse_when(doc.meta.get("published_time", ""))
        modified = parse_when(doc.meta.get("modified_time", ""))
        if not published or not modified:
            return doc
        if len(opening) < len(doc.markdown) and doc.markdown[len(opening)] != "\n":
            opening = opening.rpartition("\n")[0]
        # An author profile and optional handle preceding the dates are the page's byline.
        if author := doc.meta.get("author"):
            profile = rf"^\[{re.escape(author)}\]\([^()\s]+\)(?: \(\[@[^\]\n]+\]\([^()\s]+\)\))?$"
            opening = re.sub(profile, "Author", opening, flags=re.M)
        revisions = set()
        for _, line, own in date_fields("", opening):
            fields = line.split(r"\|")
            if (
                not own
                or len(fields) < 2
                or self.calendar(fields[0].strip()) != self.calendar(published.day)
            ):
                continue
            revision = self.labelled(fields[1].strip(), complete=True)
            if revision and revision.kind == "Updated":
                revisions.add(revision.period)
        if len(revisions) == 1:
            (day,) = revisions
            if (
                day.first == day.last
                and (visible := parse_when(day.label))
                and visible.overlaps(modified)
                and len(modified.day) == 10
                and published.day <= day.label != modified.day
            ):
                return doc.model_copy(update={"meta": {**doc.meta, "modified_time": day.label}})
        return doc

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
