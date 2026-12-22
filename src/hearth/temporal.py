"""Calendar periods that a question requests or a page explicitly states."""

import re
from calendar import monthrange
from datetime import date, datetime, timedelta
from itertools import pairwise
from urllib.parse import unquote, urlsplit

from hearth.models import Document, SearchResult
from hearth.reply_memo import per_reply
from hearth.text.article_datelines import PageDatelines, date_fields, page_date_text
from hearth.text.dates import When, month_number, on_read_day, parse_when, plausible
from hearth.text.page_date_context import (
    UPDATE_LABEL,
    article_heading,
    byline_author,
    byline_matches_day,
    date_context,
    navigation_sections,
    release_dateline,
)
from hearth.text.period_text import Period as Period  # noqa: PLC0414 - public temporal type
from hearth.text.period_text import RequestPeriod as RequestPeriod  # noqa: PLC0414 - public temporal type
from hearth.text.period_text import StatedPeriod as StatedPeriod  # noqa: PLC0414 - public temporal type
from hearth.text.period_text import saved_dates, year_first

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
    rf"|(?P<updated>{UPDATE_LABEL}(?: on)?))"
    r"(?:\s*[:·-]\s*|\s+)",
    re.I,
)
_RELATIVE = re.compile(r"\b(?:today|this week|current(?:ly)?|latest)\b", re.I)
_OPENING_CHARS = 1800
_CLOSING_LINES = 16
_PDF_OPENING_CHARS = 24_000
_PDF_PAGE = re.compile(r"^<!-- page \d+(?: \(OCR\))? -->$", re.M)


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


_DATELINES = PageDatelines(
    _LABEL,
    (_DAY_RANGE, _FULL_RANGE, _YEAR_RANGE),
    (year_first(_YEAR, _MONTH, _DAY), _DATE_TOKEN, _YEAR_TOKEN),
    _calendar,
    _span,
    (_OPENING_CHARS, _PDF_OPENING_CHARS, _PDF_PAGE),
)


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
        if stated := _DATELINES.labelled(line, established=established):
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
    if doc.meta.get("read_instead"):
        return ()  # A cached public copy can have its own dateline.
    return document_dates(doc)


def has_page_dateline(document: Document) -> bool:
    """Layout-free text can include hidden bylines. Require matching publisher markup."""
    fields = {"Published": "published_time", "Updated": "modified_time"}
    dates = [date for date in search_dates(document) if date.kind in fields]
    days = {date.kind: date.period for date in dates}
    # The rendered reader can discard a hidden old byline. A layout-free read cannot
    # choose between two labels of the same kind, even if one agrees with the metadata.
    if any(
        owned
        and (label := _DATELINES.labelled(line))
        and label.kind in fields
        and days.get(label.kind) != label.period
        for _, line, owned in date_fields(document.title or "", document.markdown)
    ):
        return False
    return bool(dates) and all(
        date.period.first == date.period.last
        and (stamp := parse_when(document.meta.get(fields[date.kind], ""))) is not None
        and stamp.day == date.period.label
        for date in dates
    )


def _without_event_datelines(doc: Document) -> Document:
    # Stripping markup can turn an event clock into a plain "Published: <date>" line.
    # Exclude its occurrences only from the date reader; keep independently stated dates.
    if not (fields := doc.meta.get("event_datelines")):
        return doc
    remaining = fields.splitlines()
    lines = []
    for line in doc.markdown.splitlines(keepends=True):
        plain = " ".join(line.replace("**", "").strip().split())
        if plain in remaining:
            remaining.remove(plain)
            lines.append("\n")
        else:
            lines.append(line)
    return doc.model_copy(
        update={
            "markdown": "".join(lines),
            "meta": {k: v for k, v in doc.meta.items() if k != "event_datelines"},
        }
    )


def document_dates(doc: Document) -> tuple[StatedPeriod, ...]:
    if not doc.ok:
        return ()
    if (saved := doc.meta.get("main_datelines")) is not None and (
        dates := saved_dates(saved)
    ) is not None:
        return dates
    doc = _without_event_datelines(doc)
    footer = None
    if doc.content_type == "html":
        text, footer = date_context(
            doc.markdown, _OPENING_CHARS, doc.title or "", (doc.url, doc.final_url)
        )
        if text != doc.markdown:
            doc = doc.model_copy(update={"markdown": text})
    original = doc
    if doc.content_type == "html":
        own = page_date_text(doc, _OPENING_CHARS)
        if own != doc.markdown:
            doc = doc.model_copy(update={"markdown": own})
    dates = _document_dates(doc, original, footer)
    if any(d.kind == "Published" for d in dates) or not (day := permalink_day(doc.final_url)):
        return _DATELINES.with_marked_dates(original, dates)
    # Some articles put the byline just outside the main text. Require the article
    # heading, a byline immediately beneath it, and the same day in the landed URL.
    lines = [line.strip() for line in doc.markdown[:_OPENING_CHARS].splitlines() if line.strip()]
    for line, following in pairwise(lines):
        heading = re.fullmatch(r"#{1,3} (.+)", line)
        if not heading or not article_heading(heading[1], doc):
            continue
        raw, separator, author = following.partition(" · ")
        if separator and byline_author(author, doc) and _calendar(raw) == day:
            dates = (StatedPeriod("Published", day, bounded=False), *dates)
            break
    return _DATELINES.with_marked_dates(original, dates)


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
            (stated := _DATELINES.labelled(line, established=True))
            and stated.kind != "Effective"
            and (stated.kind not in found or found[stated.kind].period.first < stated.period.first)
        ):
            found[stated.kind] = stated
    return found


def page_timestamp(doc: Document, key: str) -> When | None:
    when = parse_when(doc.meta.get(key, ""))
    if not when or not plausible(when, doc.fetched_at):
        return None
    if doc.content_type != "html":
        return when
    try:
        address = urlsplit(doc.final_url)
        root = address.path in ("", "/") and not (address.query or address.fragment)
    except ValueError:
        root = False
    update = key == "modified_time"
    read_day = on_read_day(when, doc.fetched_at)
    doc = _without_event_datelines(doc)
    if update and read_day and _DATELINES.body_confirms_revision(doc, when.day):
        return when
    if root and navigation_sections(doc.markdown):
        return None
    if (not update and not root) or not read_day:
        return when
    return (
        when
        if byline_matches_day(doc, when.day, _OPENING_CHARS, _calendar, update=update)
        else None
    )


def _document_dates(
    doc: Document, original: Document, footer: tuple[int, str] | None
) -> tuple[StatedPeriod, ...]:
    """The page's own labelled dates, then trusted metadata for what the page does not state.

    A date the page states wins over metadata that differs from it by more than a day:
    cdc.gov's metadata said 2026-05-12 while its footer says "Updated: August 18, 2025",
    and the ECB's reference-rate page was labelled 2026-03-23 under a "26 November 2026"
    heading (2026-11-26).
    """
    pdf = doc.content_type == "pdf"
    found = _line_dates(doc.title or "", _DATELINES.opening(doc), pdf=pdf)
    if not pdf:
        # An unlabelled date heading can date the subject (a hearing, a rate table).
        # Search publication windows need a label or publisher metadata.
        for kind, stated in _closing_dates(doc.markdown).items():
            found.setdefault(kind, stated)
    if doc.content_type == "html":
        for stated in _DATELINES.owned_fields(original, footer):
            found.setdefault(stated.kind, stated)
        release = release_dateline(
            original.final_url, original.title or "", original.markdown, _OPENING_CHARS
        )
        if (period := _calendar(release)) and period.first <= doc.fetched_at.date() + timedelta(
            days=1
        ):
            found.setdefault("Published", StatedPeriod("Published", period, bounded=False))
        for kind in ("Published", "Updated"):
            if period := _calendar(doc.meta.get("visible_" + kind.lower(), "")):
                found.setdefault(kind, StatedPeriod(kind, period, bounded=False))
    stated_kinds = set(found)
    for key, kind in (("published_time", "Published"), ("modified_time", "Updated")):
        byline = _DATELINES.byline_revision(original) if kind == "Updated" else None
        if (when := byline or page_timestamp(original, key)) and plausible(when, doc.fetched_at):
            period = _calendar(when.day)
            page = found.get(kind)
            # A release already past at fetch time can contradict metadata (Kubernetes).
            # A future conference or support deadline says nothing about the page's age.
            if (
                kind == "Updated"
                and kind not in stated_kinds
                and period
                # A read-day HTML revision already has independent backing in the article.
                and not (doc.content_type == "html" and on_read_day(when, doc.fetched_at))
                and _later_text_date(doc.markdown, period.last, doc.fetched_at.date())
            ):
                continue
            if period and not (kind in stated_kinds and page and _apart(page.period, period)):
                found[kind] = StatedPeriod(kind, period, bounded=False)
        elif kind in found and doc.fetched_at.date() < found[kind].period.first - timedelta(days=1):
            del found[kind]
    return _DATELINES.resolve(found, doc.fetched_at.date())


_LINK_TARGET = re.compile(r"\]\([^\n)]*\)|https?://[^\s<>]+|<!--.*?-->", re.S)


@per_reply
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
