"""Calendar periods and the printed wording that identifies them in a page or passage."""

import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import pairwise

from pydantic import TypeAdapter, ValidationError

MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
YEAR = r"(?:19|20)\d{2}"
DAY = re.compile(rf"(?:{MONTH}\s+\d{{1,2}}|\d{{1,2}}\s+{MONTH}),?", re.I)
DATE = re.compile(rf"{DAY.pattern}\s+{YEAR}", re.I)
PERIOD = re.compile(rf"{YEAR}|{DATE.pattern}|[1-4]Q(?:\d{{2}}|{YEAR})", re.I)
QUALIFIER = re.compile(
    rf"(?:(?:fiscal\s+)?(?:\w+\s+){{0,2}}(?:years?|months?|weeks?|quarters?)\s+ended"
    rf"|as\s+(?:of|at))(?:\s+{DAY.pattern})?",
    re.I,
)


@dataclass(frozen=True, slots=True)
class Period:
    first: date
    last: date
    label: str

    def relation(self, other: "Period") -> int:
        if self.last < other.first:
            return -1
        return int(self.first > other.last)


@dataclass(frozen=True, slots=True)
class RequestPeriod:
    period: Period
    latest: bool = False

    def note(self, stated: "StatedPeriod") -> str:
        if stated.period.relation(self.period) >= 0 or (self.latest and not stated.bounded):
            return ""
        if stated.bounded:
            if not stated.explicit:
                return f"Listing period before {self.period.label}"
            return f"Period ended before {self.period.label}"
        if stated.kind in {"Published", "Updated", "Date"}:
            return f"Date before {self.period.label}"
        return ""


@dataclass(frozen=True, slots=True)
class StatedPeriod:
    kind: str
    period: Period
    bounded: bool = True
    explicit: bool = True

    @property
    def label(self) -> str:
        return f"{self.kind}: {self.period.label}"


@dataclass(frozen=True, slots=True, kw_only=True)
class _YearFirst(StatedPeriod):
    # Resolve the established year against competing page fields and metadata before refining it.
    precise: Period


_SAVED: TypeAdapter[tuple[StatedPeriod, ...]] = TypeAdapter(tuple[StatedPeriod, ...])


def encode_dates(dates: tuple[StatedPeriod, ...]) -> str:
    return _SAVED.dump_json(dates).decode()


def saved_dates(value: str) -> tuple[StatedPeriod, ...] | None:
    try:
        return _SAVED.validate_json(value)
    except ValidationError:
        # A damaged or incompatible projection can be rebuilt from the stored page text.
        return None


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


def chronological(dates: dict[str, StatedPeriod]) -> bool:
    pub, rev = dates.get("Published"), dates.get("Updated")
    return not pub or not rev or (rev.period != pub.period and rev.period.last >= pub.period.first)


@dataclass(frozen=True, slots=True)
class LabelledPeriods:
    label: re.Pattern[str]
    ranges: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]
    dates: tuple[re.Pattern[str], re.Pattern[str], re.Pattern[str]]
    calendar: Callable[[str], Period | None]
    span: Callable[[str, str], Period | None]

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
                    return _YearFirst(kind, year_period, bounded=False, precise=period)
                period = year_period
            return StatedPeriod(kind, period, bounded=False) if period else None
        return StatedPeriod(kind, period, bounded=kind == "Effective") if period else None

    def resolve(self, found: dict[str, StatedPeriod], today: date) -> tuple[StatedPeriod, ...]:
        precise = {
            key: StatedPeriod(stated.kind, stated.precise, bounded=False)
            if isinstance(stated, _YearFirst)
            and (key == "Effective" or stated.precise.first <= today + timedelta(days=1))
            else stated
            for key, stated in found.items()
        }
        if not chronological(precise):
            if chronological(found):
                # Keep the established revision when refining publication would erase it.
                precise.update({key: found[key] for key in ("Published", "Updated")})
            else:
                del precise["Updated"]
        return tuple(
            precise[k] for k in ("Published", "Updated", "Effective", "Period") if k in precise
        )


HISTORY_LINK = re.compile(r"\[(?:publication|revision|version) history\]\(([^\s()]+)\)", re.I)
_FIELD = re.compile(
    r"^(?:[-*] )?[*_]*(?:first published|published|updated|last (?:updated|modified|reviewed))"
    r"\b[^\n]*",
    re.I | re.M,
)
_HEADING = re.compile(r"^#{1,6} ([^\n]+)", re.M)


def _single_field_group(opening: str) -> bool:
    # A new card can begin at a plain link, even without another heading or history link.
    kinds: set[str] = set()
    separated = False
    for line in opening.splitlines():
        if match := _FIELD.match(line):
            label = match[0].casefold().lstrip("-*_ ")
            kind = (
                "publication" if label.startswith(("published", "first published")) else "revision"
            )
            if separated or kind in kinds:
                return False
            kinds.add(kind)
        elif kinds and _BARE_LINK.match(line.lstrip("-* ")) and not HISTORY_LINK.fullmatch(line):
            separated = True
    return True


def _names_other_record(section: str, heading: str, fragment: str) -> bool:
    for link in re.finditer(r"^(?:[-*] )?\[([^\]\n]+)\]\(([^\s()]+)\)$", section, re.M):
        label, target = link.groups()
        if HISTORY_LINK.fullmatch(link[0]) or label.casefold() == heading.casefold():
            continue
        record = target.rstrip("/").rsplit("/", 1)[-1].split("#")[-1]
        if fragment.casefold() in (record.casefold(), "-".join(label.casefold().split())):
            return True
    return False


def _history_text(text: str, edge: int, title: str, addresses: tuple[str, str]) -> str:
    """Only one dated record under its own heading can claim a local history link."""
    opening = text[:edge]
    links = list(HISTORY_LINK.finditer(opening))
    if not links or not any(
        HISTORY_LINK.fullmatch(line) or (_FIELD.match(line) and HISTORY_LINK.search(line))
        for line in opening.splitlines()
    ):
        return text
    sections = re.split(r"(?m)(?=^#{1,6} )", opening)
    records = [s for s in sections if HISTORY_LINK.search(s) or _FIELD.search(s)]
    unique = len(links) == len(records) == 1
    for i, section in enumerate(sections):
        heading = _HEADING.match(section)
        named = bool(heading and title.casefold().split(" | ")[0] == heading[1].strip().casefold())
        single = _single_field_group(section)
        if unique and named and heading:
            level = heading[0].index(" ")
            if sum(h[0].index(" ") <= level for h in _HEADING.finditer(opening)) != 1:
                unique = False
        if unique and named and single:
            link = links[0]
            address, _, fragment = link[1].partition("#")
            if (
                fragment
                and address in ("", *addresses)
                and not _names_other_record(section, title, fragment)
            ):
                # A standalone control ends card scope; an inline field retains its link
                # for the bounded publication-field reader.
                sections[i] = re.sub(r"(?m)^" + re.escape(link[0]) + r"$", "History", section)
                continue
        if section in records and (not named or not single):
            sections[i] = _hide_fields(section)
        else:
            sections[i] = _FIELD.sub(
                lambda m: ".".ljust(len(m[0])) if HISTORY_LINK.search(m[0]) else m[0], section
            )
    return "".join(sections) + text[edge:]


_FOOTER_FIELD = re.compile(r"^(?:published|updated|last (?:updated|modified|reviewed))\b", re.I)
_FEEDBACK = re.compile(r"was this(?: (?:page|article|guide|document))? helpful\?", re.I)
_RULE = re.compile(r"(?:-{3,}|\*{3,}|_{3,})")
_ITEM_DAY = re.compile(
    rf"\b(?:{YEAR}-\d{{2}}-\d{{2}}|\d{{1,2}}/\d{{1,2}}/{YEAR}|{DAY.pattern}\s+{YEAR})\b", re.I
)
_SIDEBAR = re.compile(r"\bsidebar\b", re.I)


def _footer_field(text: str, edge: int) -> tuple[int, str] | None:
    """A closing field after the final list needs a separate page-level boundary."""
    start = max(0, len(text) - edge)
    tail = list(_NONEMPTY.finditer(text, start))[-16:]
    # Closing prose can follow a field, but a subsequent list or section means the
    # candidate did not follow the page's last list.
    while tail and not _FOOTER_FIELD.match(tail[-1][0]):
        line = tail.pop()[0].strip()
        if (
            _ITEM.match(line)
            or _BARE_LINK.match(line)
            or _HEADING.match(line)
            or _RULE.fullmatch(line)
        ):
            return None
    if len(tail) < 2:
        return None
    before = tail[-2]
    # A short licensing notice sometimes separates the feedback prompt from its date.
    license_note = bool(re.search(r"\b(?:is|are) licensed\b", before[0], re.I))
    if len(tail) > 2 and license_note and not _ITEM.match(before[0]):
        before = tail[-3]
    if not (_RULE.fullmatch(before[0]) or _FEEDBACK.fullmatch(before[0])):
        return None
    headings = _enclosing(text, before.start())
    for heading in headings:
        if _SIDEBAR.search(heading[1]):
            return heading.start(), ""
    start = headings[-1].end() if headings else 0
    if (first := _dated_list(text[start : before.start()], license_note)) is not None:
        return start + first, ""
    return tail[-1].start(), tail[-1][0]


_NONEMPTY = re.compile(r"^[^\n]*\S[^\n]*$", re.M)
_ITEM = re.compile(r"^(?:[-*+] |\d+[.)] )")
_BARE_LINK = re.compile(r"^\[[^\]\n]+\]\([^\n)]+\)")


def _dated_list(section: str, license_note: bool) -> int | None:
    """Inspect the last list back to its start, including dates on continuation lines."""
    count = 0
    bulleted = dated = False
    offset = len(section)
    first = offset
    for raw in reversed(section.splitlines(keepends=True)):
        offset -= len(raw)
        line = raw.strip()
        if not line or (not count and _RULE.fullmatch(line)):
            continue
        listed = bool(_ITEM.match(line))
        item = listed or bool(_BARE_LINK.match(line))
        visible = re.sub(r"\]\([^\n)]*\)", "]", line)
        has_date = bool(_FIELD.match(visible) or _ITEM_DAY.search(visible))
        if not item and not has_date and not raw.startswith((" ", "\t")):
            break
        dated |= has_date
        if item:
            first = offset
            count += 1
        bulleted |= listed
    # A lone card before the page's feedback and licensing notices isn't a list.
    return first if dated and count and (bulleted or count > 1 or not license_note) else None


def _enclosing(text: str, end: int) -> list[re.Match[str]]:
    parents: list[re.Match[str]] = []
    for heading in _HEADING.finditer(text, 0, end):
        level = heading[0].index(" ")
        while parents and parents[-1][0].index(" ") >= level:
            parents.pop()
        parents.append(heading)
    return parents


def _hide_fields(text: str) -> str:
    # Keep edge budgets and line boundaries stable while removing a card's date labels.
    return _FIELD.sub(lambda m: ".".ljust(len(m[0])), text)


def date_context(
    text: str, edge: int, title: str, addresses: tuple[str, str]
) -> tuple[str, tuple[int, str] | None]:
    text = _history_text(text, edge, title, addresses)
    footer = _footer_field(text, edge)
    if footer and not footer[1]:
        start = footer[0]
        return text[:start] + _hide_fields(text[start:]), None
    return text, footer


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def prose_lines(markdown: str) -> Iterator[re.Match[str]]:
    """Page prose outside code samples and quotations, with offsets into the original text."""
    fence = ""
    for m in _NONEMPTY.finditer(markdown):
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
        yield m


def starts_dated_entries(lines: list[str]) -> bool:
    """A day introducing a linked item is not a byline when the next items repeat that layout."""
    return (
        len(lines) >= 4
        and bool(_BARE_LINK.match(lines[1]))
        and any(
            _ITEM_DAY.fullmatch(day) and _BARE_LINK.match(link) for day, link in pairwise(lines[2:])
        )
    )


_SECTION = re.compile(r"^ {0,3}#{1,6} (.+)$")
_DESTINATION = re.compile(r"(?:[-*+] |\d+[.)] )?\[([^\]\n]+)\]\(([^#)\s][^)\s]*)\)")


def navigation_sections(markdown: str) -> bool:
    """Different sections sending readers to different destinations identify a landing page."""
    section = 0
    lead = False
    first: tuple[int, str] | None = None
    for match in prose_lines(markdown):
        raw = match[0].rstrip()
        heading = _SECTION.fullmatch(raw)
        if heading:
            section += 1
            lead = True
        link = _DESTINATION.fullmatch(heading[1] if heading else raw)
        # A reference after article prose is not a menu. Landing pages also put an
        # action after the description of each product or installation option.
        if section and link and (lead or link[1].casefold() in {"get started", "learn more"}):
            if first and first[0] != section and first[1] != link[2]:
                return True
            if first is None:
                first = section, link[2]
        if not heading:
            lead = False
    return False
