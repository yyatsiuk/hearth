"""What the shown postings' own reads change on the rows.

The pay a posting states for the row's place replaces a job site's chip and the row says "from
the posting"; a row of the same employer and chip whose page was not read takes the read
posting's ranges for its own place and says so. A row whose page says it expired is left out,
and so is a first-job row whose posting asks for a year or more of experience.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date

from hearth.offers.jobs import analysis
from hearth.offers.jobs.contracts import Job, JobQuery, Pay
from hearth.offers.jobs.described import whole
from hearth.offers.jobs.levels import experience_years, starting
from hearth.offers.jobs.places import cities
from hearth.offers.jobs.posting_pay import Body, Want, group_of
from hearth.offers.jobs.ranges import for_place

CLOSED = "closed when its page was read"
EXPERIENCE = "asks for experience"
_FROM_POSTING = "from the posting"
_SAME_FIGURES = "from a posting with the same figures"


def with_pay(job: Job, pay: Pay) -> Job:
    head = job.postings[0]
    marked = head.model_copy(update={"pay": pay.model_copy(update={"from_posting": True})})
    return job.model_copy(update={"postings": (marked, *job.postings[1:])})


def _pay_for(job: Job, body: Body, q: JobQuery, own: bool) -> Pay | None:
    named = tuple(dict.fromkeys(c for p in job.postings for c in cities(p.place)))
    found = (body.record if own else None) or for_place(body.text, named, q.place)
    if found is None:
        return None
    if analysis.pay(job) is None:
        return found
    return found.model_copy(update={"basis": _FROM_POSTING if own else _SAME_FIGURES})


def settle(
    jobs: Sequence[Job], bodies: Mapping[str, Body], q: JobQuery, today: date
) -> tuple[Job, ...]:
    """Rows whose feature was not known, judged again on their read page's whole words."""
    settled = []
    for job in jobs:
        body = bodies.get(f"feature|{job.key}")
        if body is None:
            settled.append(job)
            continue
        if body.closed:
            settled.append(job.model_copy(update={"status": "out", "reason": CLOSED}))
            continue
        marked = tuple(p.model_copy(update=whole(body.text, q)) for p in job.postings)
        (again,) = analysis.check(q, [marked], today)
        pay = _pay_for(again, body, q, own=True) if again.status == "match" else None
        settled.append(with_pay(again, pay) if pay is not None else again)
    return tuple(settled)


def apply(
    jobs: Sequence[Job], wants: Sequence[Want], bodies: Mapping[str, Body], q: JobQuery
) -> tuple[tuple[Job, ...], Counter[str], tuple[int, int]]:
    """The rows after their reads, what was left out and why, and how many rows took pay
    from their own posting and from a posting with the same figures."""
    read = {w.key for w in wants}
    kept: list[Job] = []
    dropped: Counter[str] = Counter()
    own_pay = same_pay = 0
    for job in jobs:
        group = group_of(job)
        body = bodies.get(group) if group else None
        own = job.key in read
        if body is not None and own and body.closed:
            dropped[CLOSED] += 1
            continue
        years = experience_years(body.text) if body is not None and own else None
        if years and starting(q.query):
            dropped[EXPERIENCE] += 1
            continue
        pay = _pay_for(job, body, q, own) if body is not None else None
        kept.append(with_pay(job, pay) if pay is not None else job)
        own_pay += pay is not None and own
        same_pay += pay is not None and not own
    return tuple(kept), dropped, (own_pay, same_pay)
