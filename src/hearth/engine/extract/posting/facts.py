"""A job posting page's own facts, written ahead of its ordinary reading.

A question about a posting's pay found the whole page or nothing: builtin.com's "250K-280K
Annually" holds no word of "pay salary range", and usajobs.gov's salary, grade and dates
sit in a side panel the reading leaves out (2026-11-26). The block holds only what the page
states: its JobPosting data, then a labelled overview panel, then the head block under the
posting's heading, then the posting's own pay sentences, each line saying where it came
from. Several ranges stay several lines; nothing is merged, added up or estimated.
"""

import re
from dataclasses import dataclass
from datetime import UTC, date
from urllib.parse import urlsplit

from hearth.engine.extract.place.text import page_lines
from hearth.engine.extract.posting.data import PostingData, Salary, posting_data, stated_date
from hearth.engine.extract.posting.panel import Field, Panel, overview_panel
from hearth.engine.extract.posting.text import (
    PageText,
    chips,
    expired,
    open_dates,
    page_text,
    relative_posted,
    statements,
)
from hearth.engine.extract.product.reading import literal
from hearth.engine.snapshot.page import PageSnapshot

WARNING = "posting_expired"
# A page with no posting data is one posting only when its address names one: a job path
# with a closed notice, or a posting address of a board employers host their jobs on.
_JOB_PATH = re.compile(r"/(?:jobs?|careers?|positions?|postings?|vacanc\w*|openings?)\b", re.I)
_BOARD_POSTING = re.compile(
    r"^(?:(?:job-)?boards\.greenhouse\.io/[a-z0-9]+/jobs/\d+"
    r"|jobs\.(?:lever\.co|ashbyhq\.com)/[^/]+/[0-9a-f-]{36}"
    r"|jobs\.smartrecruiters\.com/[^/]+/\d+"
    r"|[^/]+\.myworkdayjobs\.com/.*/job/)",
    re.I,
)
# Lines whose words come from the page's text rather than its data or panel.
_TEXT_MARKERS = (
    "head block",
    "as the posting writes it",
    "the page says",
    "**Status**",
    "estimate",
)
_K = re.compile(r"(\d+(?:\.\d+)?)\s?[kK]\b")
_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?")


@dataclass(frozen=True, slots=True)
class PostingReading:
    prefix: str
    source: str
    expired: str  # the page's words, or the valid-through date, when the posting is closed


def _read_date(snapshot: PageSnapshot) -> date:
    captured = snapshot.captured_at
    return (captured.astimezone(UTC) if captured.tzinfo else captured).date()


def _numbers(text: str) -> tuple[float, ...]:
    text = _K.sub(lambda m: f"{round(float(m[1]) * 1000):,}", text)
    return tuple(float(n.replace(",", "")) for n in _AMOUNT.findall(text))


def _agrees(salary: Salary, chip: str) -> bool:
    stated = tuple(v for v in (salary.low, salary.high) if v is not None)
    return bool(stated) and _numbers(chip) == stated


def _pay(data: PostingData | None, panel: Panel | None, text: PageText) -> list[str]:
    head = chips(text)
    lines: list[str] = []
    if data and data.salary:
        agreeing = [c for c in head if _agrees(data.salary, c.text)]
        where = "the page's data; its head block agrees" if agreeing else "the page's data"
        lines.append(f"- **Pay** {literal(data.salary.text())} ({where})")
        head = [c for c in head if c not in agreeing]
    if data and data.estimate:
        lines.append(f"- **Pay, the job site's estimate** {literal(data.estimate.text())}")
    for field in (f for f in panel.fields if f.kind == "pay") if panel else ():
        name = f"{panel.name}: {field.label}" if panel and panel.name else field.label
        lines.append(f"- **Pay** {literal(field.value)} (the page's {literal(name)})")
    for chip in head:
        whose = "the job site's estimate" if chip.estimate else "the page's head block"
        lines.append(f"- **Pay** {literal(chip.text)} ({whose})")
    shown = {c.text for c in chips(text)} | {f.value for f in (panel.fields if panel else ())}
    said, more = statements(text, shown)
    lines += [f'- **Pay, as the posting writes it** "{literal(s)}"' for s in said]
    if more:
        lines.append(f"- {more} more pay sentences in the posting.")
    return lines


def _fields(panel: Panel | None, kind: str) -> list[Field]:
    return [f for f in panel.fields if f.kind == kind] if panel else []


def _who_and_where(data: PostingData | None, panel: Panel | None) -> list[str]:
    lines = []
    if data and data.employer:
        lines.append(f"- **Employer** {literal(data.employer)}")
    places = list(data.places) if data else []
    places += [f.value for f in _fields(panel, "place") if f.value not in places]
    if places:
        lines.append(f"- **Place** {literal(' · '.join(places[:6]))}")
    if data and data.remote:
        lines.append("- **Remote** yes (the page's data)")
    lines += [f"- **{literal(f.label)}** {literal(f.value)}" for f in _fields(panel, "remote")]
    if data and data.employment:
        lines.append(f"- **Employment type** {literal(', '.join(data.employment))}")
    lines += [f"- **{literal(f.label)}** {literal(f.value)}" for f in _fields(panel, "type")]
    return lines


def _iso(us: str) -> str:
    stated = stated_date(us)
    return stated.isoformat() if stated else us


def _dates(
    data: PostingData | None, text: PageText, opened: tuple[str, str] | None, read: date
) -> list[str]:
    lines = []
    if data and data.posted:
        lines.append(f"- **Posted** {data.posted.isoformat()}")
    else:
        label, day = relative_posted(text, read)
        if label and day:
            lines.append(f'- **Posted** {day.isoformat()} (the page says "{label}" on {read})')
    if opened:
        first, last = (_iso(d) for d in opened)
        lines.append(f"- **Open** {first} to {last} (the page's Overview)")
    if data and data.valid_through:
        lines.append(f"- **Valid through** {data.valid_through.isoformat()}")
    return lines


def _status(data: PostingData | None, text: PageText, read: date) -> str:
    if said := expired(text):
        return said
    if data and data.valid_through and data.valid_through < read:
        return f"Valid through {data.valid_through.isoformat()}, before this read on {read}."
    return ""


def _text_posting(url: str, status: str) -> bool:
    """A page without posting data that is still one posting, by its address."""
    parts = urlsplit(url)
    address = f"{parts.hostname or ''}{parts.path}"
    return bool(_BOARD_POSTING.match(address) or (status and _JOB_PATH.search(parts.path)))


def posting_reading(snapshot: PageSnapshot) -> PostingReading | None:
    data = posting_data(snapshot)
    # Without posting data only an address that some status would let pass can be a posting;
    # this spares reading every other page line by line.
    if data is None and not _text_posting(snapshot.final_url, status="any"):
        return None
    lines = page_lines(snapshot)
    text = page_text(lines, data.title if data else "")
    if text is None:
        return None
    read = _read_date(snapshot)
    status = _status(data, text, read)
    if data is None and not _text_posting(snapshot.final_url, status):
        return None
    panel = overview_panel(snapshot) if data else None
    title = data.title if data else text.title
    head = f"**Job posting{', expired' if status else ''}** {literal(title)}"
    body = [
        *([f"- **Status** {literal(status)}"] if status else []),
        *_who_and_where(data, panel),
        *_pay(data, panel, text),
        *(f"- **Pay scale and grade** {literal(f.value)}" for f in _fields(panel, "grade")),
        *_dates(data, text, open_dates(lines) if panel else None, read),
    ]
    if data is None and len(body) == 0:
        return None  # a posting address whose text states neither pay nor a closing
    sources = [s for s, used in (("JSON-LD", data), ("Overview panel", panel)) if used]
    if any(marker in line for line in body for marker in _TEXT_MARKERS):
        sources.append("text")
    closing = f"*Posting facts from this page's own {', '.join(sources)}.*"
    return PostingReading("\n".join([head, *body]) + "\n\n" + closing, ", ".join(sources), status)
