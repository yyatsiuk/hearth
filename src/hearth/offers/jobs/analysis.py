"""Which joined jobs fit the query, why the others do not, and the summary over the fits."""

import re
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from statistics import median, quantiles

from hearth.offers.jobs import levels
from hearth.offers.jobs.contracts import Job, JobQuery, Pay, Period, Posting, Status, Summary
from hearth.offers.jobs.pay import meets, midpoint, range_text, starts_below, top
from hearth.offers.jobs.places import cities, fit
from hearth.offers.jobs.text import (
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
# Older than this, a row is marked "may be closed" and sorted after current rows: run 3 listed
# 2024 and early-2026 postings beside current ones and one row's page said it had expired.
OLD_DAYS = 90
_CONTRACT = re.compile(r"\b(?:contract|per diem|locum tenens|locums?)\b", re.I)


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
    remote = any(p.remote for p in postings)
    remote_only = q.place is not None and q.place.remote and q.place.city is None
    if remote_only and not remote and any((p.place or "").startswith("Hybrid") for p in postings):
        return "hybrid, requires office attendance"
    if (
        remote_only
        and not remote
        and any((p.place or "").startswith("Office attendance required") for p in postings)
    ):
        return "requires office attendance"
    found = fit(q.place, q.area_mi, named, remote)
    return None if found == "in" else _PLACE_REASONS[found]


def _pay_floor(floor: Decimal, postings: Sequence[Posting]) -> str | None:
    verdicts = [meets(p.pay, floor) for p in postings if p.pay is not None]
    if any(v is True for v in verdicts):
        return None
    return "pay below the floor" if any(v is False for v in verdicts) else "pay not stated"


def _texts(postings: Sequence[Posting]) -> list[str]:
    return [t for p in postings for t in (p.title, p.text, p.grade or "")]


def _close(asked: str, postings: Sequence[Posting]) -> bool:
    """A title holds every query word but one, not a level word, and a listing holds that one."""
    for p in postings:
        word = missing_word(asked, p.title)
        if (
            word
            and word not in levels.LEVEL
            and any(holds_word(word, text) for text in _texts(postings) if text)
        ):
            return True
    return False


def _feature(feature: str, postings: Sequence[Posting]) -> str | None:
    """None when shown; "without" only when a whole description was read; else not known."""
    texts = _texts(postings)
    if shows(feature, texts) or levels.has_kind(feature, texts):
        return None
    if any(feature in p.found for p in postings):
        return None
    if any(p.described for p in postings):
        return f"without {feature}"
    return f"{feature} not known (description not read)"


def _experience(q: JobQuery, postings: Sequence[Posting]) -> str | None:
    if not levels.starting(q.query):
        return None
    asked = [p.experience or levels.experience_years(p.text) for p in postings]
    return "asks for experience" if any(asked) else None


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
    for feature in (*q.features, *levels.asked_kinds(q.query)):
        if reason := _feature(feature, postings):
            return reason
    if reason := _experience(q, postings):
        return reason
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
    asked = levels.title_query(q.query)
    for postings in groups:
        head = postings[0]
        key = f"{head.source}/{head.ident or title_key(head.title)}"
        status: Status = "match"
        exact = any(title_matches(asked, p.title) for p in postings)
        close = not exact and _close(asked, postings)
        reason = "closed or gone" if _closed(postings, today) else None
        if reason is None:
            reason = _reason(q, postings, board) if exact or close else "other titles"
        if reason == "closed or gone":
            status = "closed"
        elif reason is not None:
            status = "out"
        day = next((p.posted for p in postings if p.posted is not None), None)
        age = (today - day).days if day is not None else None
        taken = close and not reason
        jobs.append(
            Job(key=key, postings=postings, status=status, reason=reason, close=taken, age_days=age)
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

    def key(job: Job) -> tuple[bool, bool, bool, object]:
        old = job.age_days is not None and job.age_days > OLD_DAYS
        within = (job.close, old, floor_start(q, job) is not None)
        return (*within, by_pay(job) if q.sort == "pay" else newest(job))

    return tuple(sorted(jobs, key=key))


def left_out(
    jobs: Sequence[Job], dropped: Counter[str] | None = None
) -> tuple[tuple[str, int], ...]:
    """Why postings were left out, most first; `dropped` adds rows a read page left out."""
    counts = Counter(j.reason for j in jobs if j.status != "match" and j.reason)
    counts.update(dropped or Counter())
    return tuple(counts.most_common())


def contract(job: Job) -> bool:
    """A contract, per diem or locum role: by its title, or a job site's listing words."""
    return any(
        _CONTRACT.search(p.title) or (not p.own and _CONTRACT.search(p.text)) for p in job.postings
    )


def _apart(job: Job) -> str | None:
    """Why a row's stated pay is not in the median: it spans places, is a ceiling, a contract."""
    stated = pay(job)
    if stated is None:
        return None
    if stated.several:
        return "range spans several locations"
    if stated.low is None and stated.ceiling:
        return "a ceiling only"
    if contract(job):
        return "contract or per diem"
    return "one end of a range only" if midpoint(stated) is None else None


def _contract_range(jobs: Sequence[Job]) -> tuple[int, str] | None:
    rows = [j for j in jobs if _apart(j) == "contract or per diem"]
    if not rows:
        return None
    period: Period = next((p.period for j in rows if (p := pay(j))), "hour")
    figures = [
        f
        for j in rows
        if (p := pay(j)) and p.period == period
        for f in (p.low, p.high)
        if f is not None
    ]
    return (len(rows), range_text(min(figures), max(figures), period)) if figures else None


def summary(jobs: Sequence[Job]) -> Summary | None:
    """Count, stated pay, the median and middle half of yearly midpoints, newest and oldest.

    The median rests on rows whose stated range is for the row's place; a range that spans
    several locations, a ceiling alone and a contract rate (run 3's nurse median mixed contract
    hourly rates into a year) are counted apart.
    """
    if not jobs:
        return None
    pays = [pay(j) for j in jobs]
    apart = Counter(reason for j in jobs if (reason := _apart(j)))
    mids = sorted(m for j in jobs if not _apart(j) and (m := midpoint(pay(j))) is not None)
    days = sorted(d for j in jobs if (d := posted(j)) is not None)
    low = high = None
    if len(mids) >= 2:
        q1, _, q3 = quantiles([float(m) for m in mids], n=4, method="inclusive")
        low, high = Decimal(str(round(q1))), Decimal(str(round(q3)))
    return Summary(
        count=len(jobs),
        with_pay=sum(1 for p in pays if p is not None),
        rested_on=len(mids),
        apart=tuple(apart.most_common()),
        contract=_contract_range(jobs),
        median=Decimal(str(round(median(mids)))) if mids else None,
        low_quartile=low,
        high_quartile=high,
        newest=days[-1] if days else None,
        oldest=days[0] if days else None,
    )
