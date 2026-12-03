"""One posting's line in the text reply: in full, or compact past the first rows."""

from hearth.offers.jobs import analysis
from hearth.offers.jobs.contracts import Job, JobQuery
from hearth.offers.jobs.listing_links import links
from hearth.offers.jobs.pay import yearly_text
from hearth.offers.jobs.places import cities, miles
from hearth.offers.jobs.sources import SOURCES

_MONTH_DAYS = 30.4


def name(source: str) -> str:
    return SOURCES[source].name if source in SOURCES else source


def away(q: JobQuery, job: Job) -> str:
    """How far a posting in the asked city's area is from the city itself."""
    if not q.area_mi or q.place is None or q.place.city is None:
        return ""
    named = tuple(c for p in job.postings for c in cities(p.place))
    distance = miles(named, (q.place.city, str(q.place.state))) if named else None
    return f" ({max(1, round(distance))} mi)" if distance else ""


def posted(job: Job) -> str:
    """The posted date, both dates when listings disagree, and a mark when it is old."""
    apart = analysis.dates_apart(job)
    if apart:
        text = "posted " + ", ".join(f"{day} ({name(source)})" for day, source in apart)
    else:
        day = analysis.posted(job)
        text = f"posted {day}" if day else "date not stated"
    if job.age_days is not None and job.age_days > analysis.OLD_DAYS:
        months = round(job.age_days / _MONTH_DAYS)
        text += f", {months} months ago, may be closed"
    return text


def place(job: Job) -> str:
    head = next((p for p in job.postings if p.place), job.postings[0])
    remote = any(p.remote for p in job.postings)
    if head.place:
        # A remote-or-hybrid card names its office; the reply says it is remote too.
        return (
            f"{head.place} (remote)"
            if remote and "remote" not in head.place.casefold()
            else head.place
        )
    return "Remote" if remote else "place not stated"


def pay(job: Job) -> str:
    """The pay as stated, a ceiling apart, and where it came from when not the first link."""
    stated = analysis.pay(job)
    if stated is None:
        return "pay not stated"
    text = stated.text
    if stated.ceiling and stated.low is not None:
        text += f" (ceiling: {stated.ceiling})"
    by = next((p.source for p in job.postings if p.pay is stated), job.postings[0].source)
    if stated.basis:
        return f"{text} ({stated.basis})"
    return f"{text} ({name(by)})" if by != job.postings[0].source else text


def _floor(q: JobQuery, job: Job) -> str | None:
    low = analysis.floor_start(q, job)
    stated = analysis.pay(job)
    if low is None or stated is None:
        return None
    return f"range starts at {yearly_text(low)}" + ("" if stated.period == "year" else " a year")


def full(index: int, job: Job, q: JobQuery) -> str:
    head = job.postings[0]
    grade = next((p.grade for p in job.postings if p.grade), None)
    closing = analysis.closes(job)
    employer = next((p.employer for p in job.postings if p.employer), "employer not stated")
    fields = [
        head.title,
        "close match" if job.close else None,
        employer,
        place(job) + away(q, job),
        pay(job),
        _floor(q, job),
        grade,
        posted(job),
        f"closes {closing}" if closing else None,
    ]
    first, *rest = links(job)
    addresses = [f"<{first[1]}>"]
    addresses.extend(f"also {name(site)} <{url}>" for site, url, _ in rest if url != first[1])
    return f"{index}. " + " · ".join(f for f in fields if f) + " · " + " · ".join(addresses)


def compact(index: int, job: Job, q: JobQuery) -> str:
    """Title, place, pay, posted and the first address on one line."""
    head = job.postings[0]
    employer = next((p.employer for p in job.postings if p.employer), None)
    # With an employer asked every row names it; the line leaves it out.
    title = f"{head.title} ({employer})" if employer and not q.employer else head.title
    fields = [title, place(job) + away(q, job), pay(job), posted(job).removeprefix("posted ")]
    return f"{index}. " + " · ".join(fields) + f" · <{next(links(job))[1]}>"
