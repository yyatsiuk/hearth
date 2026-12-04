"""Calendar periods that a question requests or a page explicitly states."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from urllib.parse import unquote, urlsplit

from hearth.models import Document, SearchResult
from hearth.text.article_datelines import EDGE_CHARS, EDGE_LINES, article_date_text, labelled_fields
from hearth.text.dates import (
    DATE_TOKEN,
    ISO_DATE,
    NAMED_DATE,
    YEAR,
    YEAR_RANGE,
    YEAR_TOKEN,
    Period,
    When,
    calendar_period,
    calendar_span,
    field_day,
    leading_period,
    parse_when,
    plausible,
)

_PREFIX_DATE = re.compile(rf"^({DATE_TOKEN.pattern})\s+[·—]\s+", re.I)
_STATED_YEAR = re.compile(
    rf"\b(?:tax|fiscal|calendar|school|academic|reporting) year\s+({YEAR})\b", re.I
)
_YEAR_ENDED = re.compile(rf"\b(?:fiscal )?year ended\s+({NAMED_DATE}|{ISO_DATE})\b", re.I)
_LABEL = re.compile(
    r"^(?:(?P<effective>effective(?:\s+(?:date|from|on))?|valid\s+(?:from|for))"
    r"|(?P<published>(?:first )?published(?: on)?|publication date)"
    r"|(?P<updated>(?:(?:page )?last )?(?:updated|revised|modified|reviewed)(?: on)?))"
    r"(?:\s*[:·-]\s*|\s+)",
    re.I,
)
_RELATIVE = re.compile(r"\b(?:today|this week|current(?:ly)?|latest)\b", re.I)
_DATE_HEADING = re.compile(
    rf"#{{1,6}}\s+(?:(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,?\s+)?({NAMED_DATE}|{ISO_DATE})",
    re.I,
)
_PDF_OPENING_CHARS = 24_000
_PDF_PAGE = re.compile(r"^<!-- page \d+(?: \(OCR\))? -->$", re.M)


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


def stated_period(value: str) -> Period | None:
    """The calendar period a bare date string states, such as a search engine's publishedDate."""
    return calendar_period(value)


def _named_period(text: str) -> StatedPeriod | None:
    if match := _STATED_YEAR.search(text):
        period = calendar_period(match[1])
        return StatedPeriod("Period", period) if period else None
    if match := _YEAR_ENDED.search(text):
        period = calendar_period(match[1])
        if period:
            return StatedPeriod("Year ended", period)
    return None


def _line_dates(title: str, opening: str, *, pdf: bool = False) -> dict[str, StatedPeriod]:
    found: dict[str, StatedPeriod] = {}
    if pdf:
        # Printed timetables often put the edition below the first page's table.
        # Stop at the next physical page so a later attached notice cannot date the PDF.
        opening = opening[:_PDF_OPENING_CHARS]
        parts = _PDF_PAGE.split(opening, maxsplit=2)
        opening = parts[1] if len(parts) > 1 else parts[0]
    else:
        opening = opening[:EDGE_CHARS]
    lines = [title, *(line for line in opening.splitlines() if line.strip())]
    for index, raw in enumerate(lines if pdf else lines[:EDGE_LINES]):
        line = raw.strip(" #*_\t").replace("**", "")
        if line.startswith("|"):
            continue
        match = _LABEL.match(line)
        if match and (parsed := leading_period(line[match.end() :])):
            kind = (
                "Effective"
                if match["effective"]
                else "Published"
                if match["published"]
                else "Updated"
            )
            period, bounded = parsed
            found.setdefault(kind, StatedPeriod(kind, period, kind == "Effective" and bounded))
        if (index == 0 or re.match(r"^(?:for the |the )?(?:\w+ )?year\b", line, re.I)) and (
            stated := _named_period(line)
        ):
            found.setdefault("Period", stated)
    return found


def _unique_period(value: str) -> Period | None:
    if (match := YEAR_RANGE.search(value)) and not YEAR_TOKEN.search(
        value[: match.start()] + " " + value[match.end() :]
    ):
        return calendar_span(match[1], match[2])
    dates = DATE_TOKEN.findall(value)
    years = set(YEAR_TOKEN.findall(DATE_TOKEN.sub("", value)))
    if len(dates) == 1:
        found = calendar_period(dates[0])
        if found and years <= {str(found.first.year)}:
            return found
    if not dates and len(years) == 1:
        return calendar_period(years.pop())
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
    path = re.sub(rf"(?<!\d)({YEAR})([01]\d)([0-3]\d)(?!\d)", r"\1-\2-\3", path)
    path = re.sub(rf"/({YEAR})/([01]\d)/([0-3]\d)(?=/|$)", r"/\1-\2-\3", path)
    path = path.replace("/", " ").replace("_", " ")
    return _unique_period(re.sub(r"(?<=[A-Za-z])-|-(?=[A-Za-z])", " ", path))


def permalink_day(url: str) -> Period | None:
    # A day in a publisher's article path can corroborate a dateline, never establish one.
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = re.search(rf"/({YEAR})/([01]\d)/([0-3]\d)/[^/]", path)
    return calendar_period("-".join(match.groups())) if match else None


def search_dates(doc: Document) -> tuple[StatedPeriod, ...]:
    if not doc.ok or doc.meta.get("read_instead"):
        return ()  # A cached public copy can have its own dateline.
    original = doc
    if doc.content_type == "html":
        own = article_date_text(doc.markdown)
        if own != doc.markdown:
            doc = doc.model_copy(update={"markdown": own})
    dates = _established_dates(doc, header=True, date_headings=False)
    dates = _with_permalink(doc, dates)
    return _with_fields(original, dates)


def _with_permalink(doc: Document, dates: tuple[StatedPeriod, ...]) -> tuple[StatedPeriod, ...]:
    if any(d.kind == "Published" for d in dates) or not (day := permalink_day(doc.final_url)):
        return dates
    # Some articles put the byline just outside the main text. Require the article
    # heading, a byline immediately beneath it, and the same day in the landed URL.
    lines = [line.strip() for line in doc.markdown[:EDGE_CHARS].splitlines() if line.strip()]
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
            and calendar_period(raw) == day
        ):
            return (StatedPeriod("Published", day, bounded=False), *dates)
    return dates


def without_index_dateline(snippet: str) -> str:
    """A leading engine dateline has the same uncertain origin as publishedDate."""
    return _PREFIX_DATE.sub("", snippet, count=1)


def listing_dates(result: SearchResult) -> tuple[StatedPeriod | None, StatedPeriod | None]:
    found = _line_dates(result.title, result.snippet.partition("\nPage passage:")[0])
    primary = found.get("Effective") or found.get("Period")
    # Only a page read or a publisher record sets this field on a returned listing.
    dated = None
    if result.published and (period := calendar_period(result.published)):
        dated = StatedPeriod("Date", period, bounded=False)
    if primary is None and (period := _unique_period(result.title) or _address_period(result.url)):
        primary = StatedPeriod("Period", period, explicit=False)
    return primary, dated


def _closing_dates(markdown: str) -> dict[str, StatedPeriod]:
    """Labelled dates in a page's closing lines ("About this page", "Updated: ...")."""
    lines = [line for line in markdown[-EDGE_CHARS:].splitlines() if line.strip()]
    found: dict[str, StatedPeriod] = {}
    for raw in lines[-EDGE_LINES:]:
        line = raw.strip(" #*_\t").replace("**", "")
        match = _LABEL.match(line)
        if match and not match["effective"] and (parsed := leading_period(line[match.end() :])):
            kind = "Published" if match["published"] else "Updated"
            # The latest of "Updated" and "Reviewed" is the page's own last date.
            if kind not in found or found[kind].period.first < parsed[0].first:
                found[kind] = StatedPeriod(kind, parsed[0], bounded=False)
    return found


def _heading_date(markdown: str) -> dict[str, StatedPeriod]:
    """A heading in the opening lines that is a date and nothing else ("26 November 2026")."""
    for line in markdown[:EDGE_CHARS].splitlines()[:EDGE_LINES]:
        if (match := _DATE_HEADING.fullmatch(line.strip())) and (
            period := calendar_period(match[1])
        ):
            return {"Updated": StatedPeriod("Updated", period, bounded=False)}
    return {}


def _visible_dates(doc: Document, date_headings: bool) -> dict[str, StatedPeriod]:
    pdf = doc.content_type == "pdf"
    opening = "" if pdf and doc.meta.get("pdf_first_page", "1") != "1" else doc.markdown
    found = _line_dates(doc.title or "", opening, pdf=pdf)
    if not pdf:
        # An unlabelled date heading can date the subject (a hearing, a rate table).
        # Search publication windows need a label or publisher metadata.
        headings = _heading_date(doc.markdown) if date_headings else {}
        for kind, stated in (*headings.items(), *_closing_dates(doc.markdown).items()):
            found.setdefault(kind, stated)
    return found


def _established_dates(
    doc: Document, *, header: bool = False, date_headings: bool = True
) -> tuple[StatedPeriod, ...]:
    """The page's own labelled dates, then trusted metadata for what the page does not state.

    A date the page states wins over metadata that differs from it by more than a day:
    cdc.gov's metadata said 2026-05-12 while its footer says "Updated: August 18, 2025",
    and the ECB's reference-rate page was labelled 2026-03-23 under a "26 November 2026"
    heading (2026-11-26).
    """
    found = _visible_dates(doc, date_headings)
    stated_kinds = set(found)
    for key, kind in (("published_time", "Published"), ("modified_time", "Updated")):
        value = doc.meta.get(key, "")
        if kind == "Published" and _article_meta(doc):
            value = ""  # Resolve article metadata after visible dates and the permalink.
        if (when := parse_when(value)) and plausible(when, doc.fetched_at):
            period = calendar_period(when.day)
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
    if (
        (published := found.get("Published"))
        and (updated := found.get("Updated"))
        and (updated.period.last < published.period.first or updated.period == published.period)
    ):
        del found["Updated"]
    return tuple(found[k] for k in ("Published", "Updated", "Effective", "Period") if k in found)


def _article_meta(doc: Document) -> bool:
    return doc.meta.get("published_time_source") == "og:article:published_time"


def _additional_days(
    doc: Document, missing: set[str], published: When | None, read_at: datetime
) -> dict[str, str]:
    seen: dict[str, set[str]] = {}
    eligible: dict[str, str] = {}
    if "Published" in missing and published and plausible(published, read_at):
        seen["Published"] = {published.day}
        eligible["Published"] = published.day
    for kind, value, own in labelled_fields(doc.title or "", doc.markdown, missing, bool(eligible)):
        if kind in missing and (when := field_day(value)):
            seen.setdefault(kind, set()).add(when.day)
            if own and plausible(when, read_at):
                eligible[kind] = when.day
    return {kind: day for kind, day in eligible.items() if len(seen[kind]) == 1}


def _with_fields(doc: Document, dates: tuple[StatedPeriod, ...]) -> tuple[StatedPeriod, ...]:
    found = {d.kind: d for d in dates}
    if doc.content_type == "pdf" or {"Updated", "Published"} <= found.keys():
        return dates
    read_at = doc.fetched_at if doc.fetched_at.tzinfo else doc.fetched_at.replace(tzinfo=UTC)
    article_date = parse_when(doc.meta.get("published_time", "")) if _article_meta(doc) else None
    missing = {"Updated", "Published"} - found.keys()
    if _article_meta(doc) and not article_date:
        missing.discard("Published")  # The head tags named competing publication dates.
    fields = _additional_days(doc, missing, article_date, read_at) if missing else {}
    for kind in ("Published", "Updated"):
        if kind in found or not (day := fields.get(kind)) or not (period := calendar_period(day)):
            continue
        # A supplemental date cannot displace an established date of either kind.
        other = found.get("Updated" if kind == "Published" else "Published")
        if other:
            published, updated = (
                (period, other.period) if kind == "Published" else (other.period, period)
            )
            if updated.last < published.first or updated == published:
                continue
        found[kind] = StatedPeriod(kind, period, bounded=False)
    return tuple(found[k] for k in ("Published", "Updated") if k in found) + tuple(
        d for d in dates if d.kind not in {"Published", "Updated"}
    )


def document_dates(
    doc: Document, *, header: bool = False, date_headings: bool = True
) -> tuple[StatedPeriod, ...]:
    dates = _established_dates(doc, header=header, date_headings=date_headings)
    return _with_fields(doc, dates)


_LINK_TARGET = re.compile(r"\]\([^\n)]*\)|https?://[^\s<>]+|<!--.*?-->", re.S)


def _later_text_date(markdown: str, after: date, through: date) -> bool:
    visible = _LINK_TARGET.sub(" ", markdown)
    return any(
        (p := calendar_period(m[0])) and after < p.first and p.last <= through
        for m in DATE_TOKEN.finditer(visible)
    )


def _apart(page: Period, meta: Period) -> bool:
    return abs((page.first - meta.first).days) > 1


def document_period(dates: tuple[StatedPeriod, ...]) -> StatedPeriod | None:
    return next((d for d in dates if d.kind in {"Effective", "Period", "Year ended"}), None)
