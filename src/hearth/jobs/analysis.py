"""Which joined jobs fit the query, why the others do not, and the summary over the fits."""

from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from statistics import median, quantiles

from hearth.jobs.contracts import Job, JobQuery, Pay, Posting, Status, Summary
from hearth.jobs.pay import meets, midpoint, starts_below, top
from hearth.jobs.places import cities, fit
from hearth.jobs.text import (
    holds_word,
    missing_word,
    same_employer,
    shows,
    title_key,
    title_matches,
)

_PLACE_REASONS = {"remote": "remote, not in the place", "out": "elsewhere"}
_PLACE_REASONS["unknown"] = "place not stated"
_PLACE_REASONS["unlocated"] = "place not located"
# Dates further apart than this are both shown: one role read 2026-03-01 on the employer's
# board and 2026-11-21 on a job site (twelve-task check, K1).
_DATES_APART = timedelta(days=14)


def pay(job: Job) -> Pay | None:
    """The first stated pay in link order: the employer's own before a job site's."""
    return next((p.pay for p in job.postings if p.pay is not None), None)


def posted(job: Job) -> date | None:
    return next((p.posted for p in job.postings if p.posted is not None), None)


def dates_apart(job: Job) -> tuple[tuple[date, str], ...]:
    """The first posted date in link order and the one furthest from it, when 14+ days apart."""
    stated = [(p.posted, p.source) for p in job.postings if p.posted is not None]
    if len(stated) < 2:
        return ()
    first = stated[0]
    other = max(stated[1:], key=lambda d: abs((d[0] - first[0]).days))
    return (first, other) if abs(other[0] - first[0]) > _DATES_APART else ()


def closes(job: Job) -> date | None:
    return next((p.closes for p in job.postings if p.closes is not None), None)


def _closed(postings: Sequence[Posting], today: date) -> bool:
    """The list says the posting is closed, expired or inactive, or its closing date passed."""
    return any(p.closed or (p.closes is not None and p.closes < today) for p in postings)


def _place(q: JobQuery, postings: Sequence[Posting]) -> str | None:
    named = tuple(dict.fromkeys(c for p in postings for c in cities(p.place)))
    found = fit(q.place, q.area_mi, named, any(p.remote for p in postings))
    return None if found == "in" else _PLACE_REASONS[found]


def _pay_floor(floor: Decimal, postings: Sequence[Posting]) -> str | None:
    verdicts = [meets(p.pay, floor) for p in postings if p.pay is not None]
    if any(v is True for v in verdicts):
        return None
    return "pay below the floor" if any(v is False for v in verdicts) else "pay not stated"


def _texts(postings: Sequence[Posting]) -> list[str]:
    return [t for p in postings for t in (p.title, p.text, p.grade or "")]


def _close(q: JobQuery, postings: Sequence[Posting]) -> bool:
    """A title holds every query word but one, and some listing's words hold that one."""
    for p in postings:
        if (word := missing_word(q.query, p.title)) and any(
            holds_word(word, text) for text in _texts(postings) if text
        ):
            return True
    return False


def _reason(  # noqa: PLR0911 - one reason per check, in the order they are tried
    q: JobQuery, postings: Sequence[Posting], board: bool
) -> str | None:
    if q.employer and not any(same_employer(q.employer, p.employer) for p in postings):
        return "other employers"
    # The employer's board was read in full: a listing it does not hold is not open there.
    if q.employer and board and not any(p.own for p in postings):
        return "not on the employer's board"
    if reason := _place(q, postings):
        return reason
    texts = _texts(postings)
    for feature in q.features:
        if not shows(feature, texts):
            return f"without {feature}"
    if q.start is not None:
        day = next((p.posted for p in postings if p.posted), None)
        if day is None:
            return "date not stated"
        if day < q.start:
            return "posted before the start date"
    return _pay_floor(q.min_pay, postings) if q.min_pay is not None else None


def check(
    q: JobQuery, groups: Sequence[tuple[Posting, ...]], today: date, *, board: bool = False
) -> tuple[Job, ...]:
    """Every joined job with its status; `board` says the employer's board was read in full.

    Close matches are taken only while fewer than `limit` postings match by title.
    """
    jobs = []
    for postings in groups:
        head = postings[0]
        key = f"{head.source}/{head.ident or title_key(head.title)}"
        status: Status = "match"
        exact = any(title_matches(q.query, p.title) for p in postings)
        close = not exact and _close(q, postings)
        reason = "closed or gone" if _closed(postings, today) else None
        if reason is None:
            reason = _reason(q, postings, board) if exact or close else "other titles"
        if reason == "closed or gone":
            status = "closed"
        elif reason is not None:
            status = "out"
        jobs.append(
            Job(
                key=key, postings=postings, status=status, reason=reason, close=close and not reason
            )
        )
    if sum(1 for j in jobs if j.status == "match" and not j.close) >= q.limit:
        return tuple(_not_close(j) for j in jobs)
    return tuple(jobs)


def _not_close(job: Job) -> Job:
    if not job.close:
        return job
    return job.model_copy(update={"status": "out", "reason": "other titles", "close": False})


def floor_start(q: JobQuery, job: Job) -> Decimal | None:
    """The yearly low end of a shown range that starts below the pay floor, or None."""
    return starts_below(pay(job), q.min_pay) if q.min_pay is not None else None


def ordered(q: JobQuery, jobs: Sequence[Job]) -> tuple[Job, ...]:
    """Newest first, or the highest yearly top of the stated pay first; unknowns last.

    Title matches come before close matches, and ranges that meet the floor whole before
    ranges that only reach it at the top.
    """

    def newest(job: Job) -> tuple[bool, int]:
        day = posted(job)
        return day is None, -(day.toordinal() if day else 0)

    def by_pay(job: Job) -> tuple[bool, Decimal, tuple[bool, int]]:
        value = top(pay(job))
        return value is None, -(value or Decimal(0)), newest(job)

    def key(job: Job) -> tuple[bool, bool, object]:
        within = (job.close, floor_start(q, job) is not None)
        return (*within, by_pay(job) if q.sort == "pay" else newest(job))

    return tuple(sorted(jobs, key=key))


def left_out(jobs: Sequence[Job]) -> tuple[tuple[str, int], ...]:
    counts = Counter(j.reason for j in jobs if j.status != "match" and j.reason)
    return tuple(counts.most_common())


def summary(jobs: Sequence[Job]) -> Summary | None:
    """Count, stated pay, the median and middle half of yearly midpoints, newest and oldest."""
    if not jobs:
        return None
    pays = [pay(j) for j in jobs]
    mids = sorted(m for p in pays if (m := midpoint(p)) is not None)
    days = sorted(d for j in jobs if (d := posted(j)) is not None)
    low = high = None
    if len(mids) >= 2:
        q1, _, q3 = quantiles([float(m) for m in mids], n=4, method="inclusive")
        low, high = Decimal(str(round(q1))), Decimal(str(round(q3)))
    return Summary(
        count=len(jobs),
        with_pay=sum(1 for p in pays if p is not None),
        median=Decimal(str(round(median(mids)))) if mids else None,
        low_quartile=low,
        high_quartile=high,
        newest=days[-1] if days else None,
        oldest=days[0] if days else None,
    )
