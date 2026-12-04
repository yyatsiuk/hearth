"""Calendar periods that a question requests or a page explicitly states."""

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from urllib.parse import unquote, urlsplit

from hearth.models import Document, SearchResult
from hearth.text.article_datelines import article_date_text, date_fields, marked_edges
from hearth.text.dates import EARLIEST_YEAR, month_number, parse_when, plausible

_YEAR = r"(?:19|20)[0-9]{2}"
_MONTH = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?"
    r"|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DAY = r"[0-9]{1,2}"
_ISO = rf"{_YEAR}-[0-9]{{2}}(?:-[0-9]{{2}})?"
_NAMED = rf"(?:{_MONTH}\.?\s+{_DAY},?\s+{_YEAR}|{_DAY}\s+{_MONTH}\.?\s+{_YEAR})"
# Delimit years from identifiers, versions, decimal numbers and partial ISO dates.
_YEAR_TOKEN = re.compile(rf"(?<![\w./-][0-9])(?<!\w)(?<![0-9][./-]){_YEAR}(?!\w|[-./][0-9])")
_DATE_TOKEN = re.compile(
    rf"(?<!\w)(?:{_NAMED}|{_MONTH}\.?\s+{_YEAR}|{_ISO})(?!\w|[-./][0-9])", re.I
)
_PREFIX_DATE = re.compile(rf"^({_DATE_TOKEN.pattern})\s+[·—]\s+", re.I)
_YEAR_RANGE = re.compile(rf"(?<![\w-])({_YEAR})\s*[\u2013\u2014-]\s*({_YEAR})(?![\w-])")
_RANGE_SEPARATOR = r"\s*(?:[\u2013\u2014-]|\bthrough\b|\buntil\b|\bto\b)\s*"
_DAY_RANGE = re.compile(
    rf"^({_MONTH})\.?\s+({_DAY}){_RANGE_SEPARATOR}({_DAY})"
    rf"(?:\s*(?:&|and)\s*({_MONTH})\.?\s+{_DAY}{_RANGE_SEPARATOR}({_DAY}))?,?\s+({_YEAR})\b",
    re.I,
)
_FULL_RANGE = re.compile(rf"^({_NAMED}|{_ISO}){_RANGE_SEPARATOR}({_NAMED}|{_ISO})\b", re.I)
_STATED_YEAR = re.compile(
    rf"\b(?:tax|fiscal|calendar|school|academic|reporting) year\s+({_YEAR})\b", re.I
)
_YEAR_ENDED = re.compile(rf"\b(?:fiscal )?year ended\s+({_NAMED}|{_ISO})\b", re.I)
_LABEL = re.compile(
    r"^(?:(?P<effective>effective(?:\s+(?:date|from|on))?|valid\s+(?:from|for))"
    r"|(?P<published>(?:first )?published(?: on)?|publication date)"
    r"|(?P<updated>(?:(?:page )?last )?(?:updated|revised|modified|reviewed)(?: on)?))"
    r"(?:\s*[:·-]\s*|\s+)",
    re.I,
)
# A year followed by a named month states a more precise date than the bare year.
_YEAR_FIRST = re.compile(rf"{_YEAR}\s+{_MONTH}\.?(?:\s+{_DAY}(?![:\d]))?(?!\w|[./-]\d)", re.I)
# A list item can explain somebody else's date. Only a clock, zone and closing punctuation
# may follow a complete dateline on this route.
_DATELINE_END = re.compile(
    r"(?:[, \t]+(?:at )?(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?: ?[AP]M)?)?"
    r"(?:\s*(?:UTC|GMT|Z|[ECMP][DS]T|CEST|CET|BST|JST|AEST|AEDT)(?:[+-]\d{2}:?\d{2})?|\s*[+-]\d{2}:?\d{2})?"
    r"[\s.)\]]*",
    re.I,
)
_RELATIVE = re.compile(r"\b(?:today|this week|current(?:ly)?|latest)\b", re.I)
_OPENING_CHARS = 1800
_CLOSING_LINES = 16
_HEADING_LINES = 16
_DATE_HEADING = re.compile(
    rf"#{{1,6}}\s+(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,?\s+)?({_NAMED}|{_ISO})", re.I
)
_PDF_OPENING_CHARS = 24_000
_PDF_PAGE = re.compile(r"^<!-- page \d+(?: \(OCR\))? -->$", re.M)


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


def _named_date(value: str) -> str:
    parts = value.replace(",", " ").replace(".", "").split()
    if not 2 <= len(parts) <= 3 or len(parts[-1]) != 4 or not parts[-1].isdecimal():
        return ""
    if parts[0].isdecimal() and len(parts) == 3:
        parts[0], parts[1] = parts[1], parts[0]
    if (month := month_number(parts[0])) is None:
        return ""
    if len(parts) == 3 and not parts[1].isdecimal():
        return ""
    day = f"-{int(parts[1]):02d}" if len(parts) == 3 else ""
    return f"{parts[-1]}-{month:02d}{day}"


def _calendar(value: str) -> Period | None:
    when = parse_when(value) or parse_when(_named_date(value))
    if when is None:
        return None
    label = when.day
    values = tuple(map(int, label.split("-")))
    year = values[0]
    if len(values) == 1:
        return Period(date(year, 1, 1), date(year, 12, 31), label)
    if len(values) == 2:
        month = values[1]
        return Period(date(year, month, 1), date(year, month, monthrange(year, month)[1]), label)
    day = date.fromisoformat(label)
    return Period(day, day, label)


def stated_period(value: str) -> Period | None:
    """The calendar period a bare date string states, such as a search engine's publishedDate."""
    return _calendar(value)


def _span(first: str, last: str) -> Period | None:
    start, end = _calendar(first), _calendar(last)
    if start is None or end is None or start.first > end.last:
        return None
    return Period(start.first, end.last, f"{start.label} to {end.label}")


def _labelled(
    line: str, *, complete: bool = False, established: bool = False
) -> StatedPeriod | None:
    if not (label := _LABEL.match(line)) or not label.lastgroup:
        return None
    kind = label.lastgroup.title()
    text = line[label.end() :]
    match = (
        _DAY_RANGE.match(text)
        or _FULL_RANGE.match(text)
        or _YEAR_RANGE.match(text)
        or _YEAR_FIRST.match(text)
        or _DATE_TOKEN.match(text)
        or _YEAR_TOKEN.match(text)
    )
    if not match or (complete and not _DATELINE_END.fullmatch(text[match.end() :])):
        return None
    if match.re is _DAY_RANGE:
        month, first, last, end_month, end_day, year = match.groups()
        period = _span(f"{month} {first} {year}", f"{end_month or month} {end_day or last} {year}")
    elif match.re in (_FULL_RANGE, _YEAR_RANGE):
        period = _span(match[1], match[2])
    else:
        period = _calendar(match[0])
        if established and match.re is _YEAR_FIRST and (year_period := _calendar(text[:4])):
            if period:
                return _YearFirst(kind, year_period, bounded=False, precise=period)
            period = year_period
        return StatedPeriod(kind, period, bounded=False) if period else None
    return StatedPeriod(kind, period, bounded=kind == "Effective") if period else None


def _named_period(text: str) -> StatedPeriod | None:
    if match := _STATED_YEAR.search(text):
        period = _calendar(match[1])
        return StatedPeriod("Period", period) if period else None
    if match := _YEAR_ENDED.search(text):
        period = _calendar(match[1])
        if period:
            return StatedPeriod("Year ended", period)
    return None


def _line_dates(
    title: str, opening: str, *, pdf: bool = False, established: bool = True
) -> dict[str, StatedPeriod]:
    found: dict[str, StatedPeriod] = {}
    if not pdf:
        opening = opening[:_OPENING_CHARS]
    lines = [title, *(line for line in opening.splitlines() if line.strip())]
    for index, raw in enumerate(lines if pdf else lines[:16]):
        line = raw.strip(" #*_\t").replace("**", "")
        if line.startswith("|"):
            continue
        if stated := _labelled(line, established=established):
            found.setdefault(stated.kind, stated)
        if (index == 0 or re.match(r"^(?:for the |the )?(?:\w+ )?year\b", line, re.I)) and (
            stated := _named_period(line)
        ):
            found.setdefault("Period", stated)
    return found


def _unique_period(value: str) -> Period | None:
    if (match := _YEAR_RANGE.search(value)) and not _YEAR_TOKEN.search(
        value[: match.start()] + " " + value[match.end() :]
    ):
        return _span(match[1], match[2])
    dates = _DATE_TOKEN.findall(value)
    years = set(_YEAR_TOKEN.findall(_DATE_TOKEN.sub("", value)))
    if len(dates) == 1:
        found = _calendar(dates[0])
        if found and years <= {str(found.first.year)}:
            return found
    if not dates and len(years) == 1:
        return _calendar(years.pop())
    return None


def requested_period(question: str, *, today: date | None = None) -> RequestPeriod | None:
    relative = _RELATIVE.search(question)
    # Explicit dates win when both are present, e.g. "latest October 2026 CPI".
    if period := _unique_period(question):
        return RequestPeriod(period)
    if relative is None:
        return None
    today = today or datetime.now().astimezone().date()
    word = relative[0].lower()
    if word == "today":
        return RequestPeriod(Period(today, today, today.isoformat()))
    if word == "this week":
        monday = today - timedelta(days=today.weekday())
        return RequestPeriod(Period(monday, monday + timedelta(days=6), monday.isoformat()))
    return RequestPeriod(Period(today, today, today.isoformat()), latest=True)


def _address_period(url: str) -> Period | None:
    try:
        path = unquote(urlsplit(url).path)
    except ValueError:
        return None
    # A compact filing date has a distinct eight-digit token. Other sequences of
    # digits in paths (release serial numbers, internal IDs) don't identify a year.
    path = re.sub(rf"(?<!\d)({_YEAR})([01]\d)([0-3]\d)(?!\d)", r"\1-\2-\3", path)
    path = re.sub(rf"/({_YEAR})/([01]\d)/([0-3]\d)(?=/|$)", r"/\1-\2-\3", path)
    path = path.replace("/", " ").replace("_", " ")
    return _unique_period(re.sub(r"(?<=[A-Za-z])-|-(?=[A-Za-z])", " ", path))


def permalink_day(url: str) -> Period | None:
    # A day in a publisher's article path can corroborate a dateline, never establish one.
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = re.search(rf"/({_YEAR})/([01]\d)/([0-3]\d)/[^/]", path)
    return _calendar("-".join(match.groups())) if match else None


def search_dates(doc: Document) -> tuple[StatedPeriod, ...]:
    if not doc.ok or doc.meta.get("read_instead"):
        return ()  # A cached public copy can have its own dateline.
    return _with_marked_dates(doc, _search_dates(doc))


def _search_dates(doc: Document) -> tuple[StatedPeriod, ...]:
    if doc.content_type == "html":
        own = article_date_text(doc.markdown)
        if own != doc.markdown:
            doc = doc.model_copy(update={"markdown": own})
    dates = _document_dates(doc, header=True, date_headings=False)
    if any(d.kind == "Published" for d in dates) or not (day := permalink_day(doc.final_url)):
        return dates
    # Some articles put the byline just outside the main text. Require the article
    # heading, a byline immediately beneath it, and the same day in the landed URL.
    lines = [line.strip() for line in doc.markdown[:_OPENING_CHARS].splitlines() if line.strip()]
    title = (doc.title or "").casefold()
    for line, following in pairwise(lines):
        heading = re.fullmatch(r"#{1,3} (.+)", line)
        if not heading or not re.fullmatch(
            re.escape(heading[1].casefold()) + r"(?:\s+[|\u2014\u2013-]\s+.+)?", title
        ):
            continue
        raw, separator, author = following.partition(" · ")
        if (
            separator
            and (
                re.match(r"by\s+\S", author, re.I)
                or re.search(r"\b(?:team|staff|editors?)$", author, re.I)
                or author == doc.meta.get("author")
            )
            and _calendar(raw) == day
        ):
            return (StatedPeriod("Published", day, bounded=False), *dates)
    return dates


def without_index_dateline(snippet: str) -> str:
    """A leading engine dateline has the same uncertain origin as publishedDate."""
    return _PREFIX_DATE.sub("", snippet, count=1)


def listing_dates(result: SearchResult) -> tuple[StatedPeriod | None, StatedPeriod | None]:
    found = _line_dates(
        result.title, result.snippet.partition("\nPage passage:")[0], established=False
    )
    primary = found.get("Effective") or found.get("Period")
    # Only a page read or a publisher record sets this field on a returned listing.
    dated = None
    if result.published and (period := _calendar(result.published)):
        dated = StatedPeriod("Date", period, bounded=False)
    if primary is None and (period := _unique_period(result.title) or _address_period(result.url)):
        primary = StatedPeriod("Period", period, explicit=False)
    return primary, dated


def _closing_dates(markdown: str) -> dict[str, StatedPeriod]:
    """Labelled dates in a page's closing lines ("About this page", "Updated: ...")."""
    lines = [line for line in markdown[-_OPENING_CHARS:].splitlines() if line.strip()]
    found: dict[str, StatedPeriod] = {}
    for raw in lines[-_CLOSING_LINES:]:
        line = raw.strip(" #*_\t").replace("**", "")
        # The latest of "Updated" and "Reviewed" is the page's own last date.
        if (
            (stated := _labelled(line, established=True))
            and stated.kind != "Effective"
            and (stated.kind not in found or found[stated.kind].period.first < stated.period.first)
        ):
            found[stated.kind] = stated
    return found


def _heading_date(markdown: str) -> dict[str, StatedPeriod]:
    """A heading in the opening lines that is a date and nothing else ("26 November 2026")."""
    for line in markdown[:_OPENING_CHARS].splitlines()[:_HEADING_LINES]:
        if (match := _DATE_HEADING.fullmatch(line.strip())) and (period := _calendar(match[1])):
            return {"Updated": StatedPeriod("Updated", period, bounded=False)}
    return {}


def _opening(doc: Document) -> str:
    if doc.content_type != "pdf":
        return doc.markdown[:_OPENING_CHARS]
    if doc.meta.get("pdf_first_page", "1") != "1":
        return ""
    # Printed timetables often state the edition below the first table, before the next page.
    parts = _PDF_PAGE.split(doc.markdown[:_PDF_OPENING_CHARS], maxsplit=2)
    return parts[1] if len(parts) > 1 else parts[0]


def _chronological(dates: dict[str, StatedPeriod]) -> bool:
    pub, rev = dates.get("Published"), dates.get("Updated")
    return not pub or not rev or (rev.period != pub.period and rev.period.last >= pub.period.first)


def _with_marked_dates(doc: Document, dates: tuple[StatedPeriod, ...]) -> tuple[StatedPeriod, ...]:
    found = {d.kind: d for d in dates}
    title, opening = doc.title or "", _opening(doc)
    pdf = doc.content_type == "pdf"
    markdown = opening if pdf else doc.markdown
    candidates = {
        pos: stated
        for pos, line, head in marked_edges(title, markdown, opening, _OPENING_CHARS, pdf=pdf)
        if (stated := _labelled(line, complete=True))
        and stated.kind not in found
        and (head or stated.kind != "Effective")
    }
    if not candidates:
        return dates
    seen: dict[str, set[Period]] = {}
    eligible: dict[str, StatedPeriod] = {}
    for pos, line, own in date_fields(title, markdown):
        if stated := candidates.get(pos) or _labelled(line):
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


def document_dates(
    doc: Document, *, header: bool = False, date_headings: bool = True
) -> tuple[StatedPeriod, ...]:
    return _with_marked_dates(doc, _document_dates(doc, header=header, date_headings=date_headings))


def _document_dates(
    doc: Document, *, header: bool = False, date_headings: bool = True
) -> tuple[StatedPeriod, ...]:
    """The page's own labelled dates, then trusted metadata for what the page does not state.

    A date the page states wins over metadata that differs from it by more than a day:
    cdc.gov's metadata said 2026-05-12 while its footer says "Updated: August 18, 2025",
    and the ECB's reference-rate page was labelled 2026-03-23 under a "26 November 2026"
    heading (2026-11-26).
    """
    pdf = doc.content_type == "pdf"
    found = _line_dates(doc.title or "", _opening(doc), pdf=pdf)
    if not pdf:
        # An unlabelled date heading can date the subject (a hearing, a rate table).
        # Search publication windows need a label or publisher metadata.
        headings = _heading_date(doc.markdown) if date_headings else {}
        for kind, stated in (
            *headings.items(),
            *_closing_dates(doc.markdown).items(),
        ):
            found.setdefault(kind, stated)
    stated_kinds = set(found)
    for key, kind in (("published_time", "Published"), ("modified_time", "Updated")):
        if (when := parse_when(doc.meta.get(key, ""))) and plausible(when, doc.fetched_at):
            period = _calendar(when.day)
            page = found.get(kind)
            # A release already past at fetch time can contradict metadata (Kubernetes).
            # A future conference or support deadline says nothing about the page's age.
            if (
                header
                and kind == "Updated"
                and kind not in stated_kinds
                and period
                and _later_text_date(doc.markdown, period.last, doc.fetched_at.date())
            ):
                continue
            if period and not (kind in stated_kinds and page and _apart(page.period, period)):
                found[kind] = StatedPeriod(kind, period, bounded=False)
        elif kind in found and doc.fetched_at.date() < found[kind].period.first - timedelta(days=1):
            del found[kind]
    return _resolved_periods(found, doc.fetched_at.date())


def _resolved_periods(found: dict[str, StatedPeriod], today: date) -> tuple[StatedPeriod, ...]:
    precise = {
        key: StatedPeriod(stated.kind, stated.precise, bounded=False)
        if isinstance(stated, _YearFirst)
        and (key == "Effective" or stated.precise.first <= today + timedelta(days=1))
        else stated
        for key, stated in found.items()
    }
    if not _chronological(precise):
        if _chronological(found):
            # Keep a separately established revision when a more precise publication would erase it.
            precise.update({key: found[key] for key in ("Published", "Updated")})
        else:
            del precise["Updated"]
    return tuple(
        precise[k] for k in ("Published", "Updated", "Effective", "Period") if k in precise
    )


_LINK_TARGET = re.compile(r"\]\([^\n)]*\)|https?://[^\s<>]+|<!--.*?-->", re.S)


def _later_text_date(markdown: str, after: date, through: date) -> bool:
    visible = _LINK_TARGET.sub(" ", markdown)
    return any(
        (p := _calendar(m[0])) and after < p.first and p.last <= through
        for m in _DATE_TOKEN.finditer(visible)
    )


def _apart(page: Period, meta: Period) -> bool:
    return abs((page.first - meta.first).days) > 1


def document_period(dates: tuple[StatedPeriod, ...]) -> StatedPeriod | None:
    return next((d for d in dates if d.kind in {"Effective", "Period", "Year ended"}), None)
