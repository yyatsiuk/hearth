"""Which joined jobs fit the query, why the others do not, and the summary over the fits."""

from collections import Counter
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from statistics import median, quantiles

from hearth.jobs.contracts import Job, JobQuery, Pay, Posting, Status, Summary
from hearth.jobs.pay import meets, midpoint, top
from hearth.jobs.places import cities, fit
from hearth.jobs.text import same_employer, shows, title_key, title_matches

_PLACE_REASONS = {"remote": "remote, not in the place", "out": "elsewhere"}
_PLACE_REASONS["unknown"] = "place not stated"


def pay(job: Job) -> Pay | None:
    """The first stated pay in link order: the employer's own before a job site's."""
    return next((p.pay for p in job.postings if p.pay is not None), None)


def posted(job: Job) -> date | None:
    return next((p.posted for p in job.postings if p.posted is not None), None)


def closes(job: Job) -> date | None:
    return next((p.closes for p in job.postings if p.closes is not None), None)


def _closed(postings: Sequence[Posting], today: date) -> bool:
    """The list says the posting is closed, expired or inactive, or its closing date passed."""
    return any(p.closed or (p.closes is not None and p.closes < today) for p in postings)


def _place(q: JobQuery, postings: Sequence[Posting]) -> str | None:
    named = tuple(dict.fromkeys(c for p in postings for c in cities(p.place)))
    found = fit(q.place, q.radius_mi, named, any(p.remote for p in postings))
    return None if found == "in" else _PLACE_REASONS[found]


def _pay_floor(floor: Decimal, postings: Sequence[Posting]) -> str | None:
    verdicts = [meets(p.pay, floor) for p in postings if p.pay is not None]
    if any(v is True for v in verdicts):
        return None
    return "pay below the floor" if any(v is False for v in verdicts) else "pay not stated"


def _reason(  # noqa: PLR0911 - one reason per check, in the order they are tried
    q: JobQuery, postings: Sequence[Posting], board: bool
) -> str | None:
    if not any(title_matches(q.query, p.title) for p in postings):
        return "other titles"
    if q.employer and not any(same_employer(q.employer, p.employer) for p in postings):
        return "other employers"
    # The employer's board was read in full: a listing it does not hold is not open there.
    if q.employer and board and not any(p.own for p in postings):
        return "not on the employer's board"
    if reason := _place(q, postings):
        return reason
    texts = [t for p in postings for t in (p.title, p.text, p.grade or "")]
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
    """Every joined job with its status; `board` says the employer's board was read in full."""
    jobs = []
    for postings in groups:
        head = postings[0]
        key = f"{head.source}/{head.ident or title_key(head.title)}"
        status: Status = "match"
        reason = "closed or gone" if _closed(postings, today) else _reason(q, postings, board)
        if reason == "closed or gone":
            status = "closed"
        elif reason is not None:
            status = "out"
        jobs.append(Job(key=key, postings=postings, status=status, reason=reason))
    return tuple(jobs)


def ordered(q: JobQuery, jobs: Sequence[Job]) -> tuple[Job, ...]:
    """Newest first, or the highest yearly top of the stated pay first; unknowns last."""

    def newest(job: Job) -> tuple[bool, int]:
        day = posted(job)
        return day is None, -(day.toordinal() if day else 0)

    if q.sort == "pay":
        return tuple(
            sorted(jobs, key=lambda j: (top(pay(j)) is None, -(top(pay(j)) or 0), newest(j)))
        )
    return tuple(sorted(jobs, key=newest))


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
