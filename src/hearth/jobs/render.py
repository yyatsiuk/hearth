"""The job reply: a header, a summary, one row per posting and the source lines; or JSON."""

from collections import Counter
from typing import Any

from hearth.cars.contracts import _exact_json
from hearth.jobs import analysis
from hearth.jobs.breakdown import by_place, by_team
from hearth.jobs.contracts import Job, JobQuery, JobReport, Summary
from hearth.jobs.pay import yearly_text
from hearth.jobs.places import cities, miles
from hearth.jobs.sources import BOARD_ORDER, SOURCES

_FAILED = {"refused": "Refused", "paywall": "Refused", "error": "Failed"}
_SORTED = " · sorted by the top of the stated range"


def name(source: str) -> str:
    return SOURCES[source].name if source in SOURCES else source


def _header(r: JobReport) -> str:
    close = f" ({r.close} close)" if r.close else ""
    return (
        f"{r.query.label}: {r.read} postings read, {r.distinct} distinct, "
        f"{r.matched} match{close}, {r.with_pay} of them state pay"
        + (_SORTED if r.query.sort == "pay" else "")
    )


def _counts(label: str, counts: tuple[tuple[str, int], ...]) -> str | None:
    return f"{label}: " + ", ".join(f"{k} {n}" for k, n in counts) if counts else None


def _breakdown(r: JobReport) -> list[str]:
    """Where the matches are and their teams, when more match than the rows show."""
    if len(r.jobs) <= r.query.limit:
        return []
    found = [
        _counts("by place (a posting may name several)", by_place(r.jobs)),
        _counts("by team", by_team(r.jobs)),
    ]
    return [part for part in found if part]


def _summary(s: Summary, r: JobReport) -> str:
    own = f" ({r.pay_read} from the posting itself)" if r.pay_read else ""
    parts = [f"{s.count} matching", f"{s.with_pay} state pay{own}"]
    if s.median is not None:
        spread = ""
        if s.low_quartile is not None and s.high_quartile is not None:
            spread = (
                f", middle half {yearly_text(s.low_quartile)} to {yearly_text(s.high_quartile)}"
            )
        parts.append(f"median {yearly_text(s.median)} a year{spread} (midpoints of stated ranges)")
    if s.newest is not None and s.oldest is not None:
        parts.append(f"newest {s.newest}, oldest {s.oldest}")
    return "Summary · " + " · ".join((*parts, *_breakdown(r)))


def _away(q: JobQuery, job: Job) -> str:
    """How far a posting in the asked city's area is from the city itself."""
    if not q.area_mi or q.place is None or q.place.city is None:
        return ""
    named = tuple(c for p in job.postings for c in cities(p.place))
    distance = miles(named, (q.place.city, str(q.place.state))) if named else None
    return f" ({max(1, round(distance))} mi)" if distance else ""


def _posted(job: Job) -> str:
    apart = analysis.dates_apart(job)
    if apart:
        return "posted " + ", ".join(f"{day} ({name(source)})" for day, source in apart)
    day = analysis.posted(job)
    return f"posted {day}" if day else "date not stated"


def _place(job: Job) -> str:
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


def _floor(r: JobReport, job: Job) -> str | None:
    low = analysis.floor_start(r.query, job)
    stated = analysis.pay(job)
    if low is None or stated is None:
        return None
    return f"range starts at {yearly_text(low)}" + ("" if stated.period == "year" else " a year")


def _row(index: int, job: Job, r: JobReport) -> str:
    head = job.postings[0]
    stated = analysis.pay(job)
    by = next((p.source for p in job.postings if p.pay is stated), head.source)
    pay = f"{stated.text} ({name(by)})" if stated and by != head.source else None
    pay = pay or (stated.text if stated else "pay not stated")
    grade = next((p.grade for p in job.postings if p.grade), None)
    closing = analysis.closes(job)
    employer = next((p.employer for p in job.postings if p.employer), "employer not stated")
    fields = [
        head.title,
        "close match" if job.close else None,
        employer,
        _place(job) + _away(r.query, job),
        pay,
        _floor(r, job),
        grade,
        _posted(job),
        f"closes {closing}" if closing else None,
    ]
    links = [f"<{head.url}>"]
    links.extend(f"also {name(p.source)} <{p.url}>" for p in job.postings[1:] if p.url != head.url)
    return f"{index}. " + " · ".join(f for f in fields if f) + " · " + " · ".join(links)


def _read_line(r: JobReport) -> list[str]:
    read = []
    for s in (s for s in r.sources if s.read):
        total = f" of {s.total:,}" if s.total is not None else ""
        pages = f" ({s.pages} pages)" if s.pages > 1 else ""
        unread = "".join(f"; {note}" for note in s.unread)
        read.append(f"{name(s.source)} {s.read}{total} read{pages}, {s.matched} matched{unread}")
    return ["Sources · " + " · ".join(read)] if read else []


def _no_board(r: JobReport) -> str | None:
    boards = [c for c in r.coverage if c.source in BOARD_ORDER]
    if len(boards) < len(BOARD_ORDER) or any(c.status != "not_found" for c in boards):
        return None
    names = ", ".join(name(k).removesuffix(" board") for k in BOARD_ORDER)
    return (
        f"No board · {r.query.employer}'s own board is on none of the systems hearth reads "
        f"({names}); the job sites were read."
    )


def _posting_reads(r: JobReport) -> list[str]:
    if not r.posting_reads:
        return []
    missed = [
        c.reason.removeprefix("Not read: ").rstrip(".") for c in r.posting_reads if c.status != "ok"
    ]
    line = f"Pay from postings · {len(r.posting_reads)} asked, {r.pay_read} state pay"
    unread = "; ".join(f"{n} not read: {why}" for why, n in Counter(missed).items())
    return [line + (f"; {unread}" if unread else "")]


def _sources(r: JobReport) -> list[str]:
    """Rows read per source; failure lines only for a source that gave no rows."""
    seen = {s.source for s in r.sources if s.read}
    no_board = _no_board(r)
    empty: list[str] = []
    failed: dict[str, list[str]] = {}
    for c in r.coverage:
        if c.source in seen or (no_board and c.source in BOARD_ORDER):
            continue
        if c.status in _FAILED:
            reason = c.reason.rstrip(".")
            failed.setdefault(_FAILED[c.status], []).append(f"{name(c.source)} ({reason})")
        elif c.status in {"empty", "not_found"}:
            empty.append(f"{name(c.source)} ({c.reason.rstrip('.').casefold()})")
    lines = [*_read_line(r), *_posting_reads(r)]
    if no_board:
        lines.append(no_board)
    if empty:
        lines.append("Nothing from · " + ", ".join(dict.fromkeys(empty)))
    lines.extend(f"{label} · {', '.join(dict.fromkeys(items))}" for label, items in failed.items())
    return lines


def render(r: JobReport) -> str:
    lines = [_header(r)]
    if r.summary is None:
        lines.append(f"No posting matched {r.query.label} in the sources read.")
        if r.near:
            near = " · ".join(f"{title} ({name(source)})" for title, source in r.near)
            lines.append(f"Closest titles read · {near}")
    else:
        lines.append(_summary(r.summary, r))
        shown = r.jobs[: r.query.limit]
        lines.extend(_row(i, job, r) for i, job in enumerate(shown, 1))
        if len(r.jobs) > len(shown):
            lines.append(f"{len(r.jobs) - len(shown)} more matching postings in the JSON reply.")
    if r.left_out:
        lines.append("Left out · " + ", ".join(f"{n} {reason}" for reason, n in r.left_out))
    lines.extend(_sources(r))
    lines.extend(f"Note · {note}" for note in r.notes)
    return "\n".join(lines)


def _link(site: str, url: str, src: int | None, own: bool) -> dict[str, Any]:
    return {"site": site, "url": url, "src": src, **({"own": True} if own else {})}


def _job(job: Job, index: dict[str, int], r: JobReport) -> dict[str, Any]:
    stated = analysis.pay(job)
    fields: dict[str, Any] = {
        "title": job.postings[0].title,
        "close": job.close or None,
        "employer": next((p.employer for p in job.postings if p.employer), None),
        "place": _place(job),
        "remote": any(p.remote for p in job.postings) or None,
        "pay": stated.text if stated else None,
        "pay_low": stated.low if stated else None,
        "pay_high": stated.high if stated else None,
        "pay_period": stated.period if stated else None,
        "pay_from": "posting" if stated and stated.from_posting else None,
        "range_starts_at": analysis.floor_start(r.query, job),
        "grade": next((p.grade for p in job.postings if p.grade), None),
        "posted": analysis.posted(job),
        "closes": analysis.closes(job),
        "links": [_link(p.source, p.url, index.get(p.ref.url), p.own) for p in job.postings],
    }
    return {key: value for key, value in fields.items() if value is not None}


def report_json(r: JobReport) -> str:
    """Compact JSON: each page read named once; postings point at the pages by index."""
    sources = [
        {
            "site": c.source,
            "url": c.url,
            "read_at": c.read_at,
            "status": c.status,
            "reason": c.reason,
        }
        for c in r.coverage
    ]
    index = {c.url: i for i, c in enumerate(r.coverage)}
    data = {
        "query": r.query.model_dump(mode="python", exclude_defaults=True),
        "read": r.read,
        "distinct": r.distinct,
        "matched": r.matched,
        "with_pay": r.with_pay,
        "summary": r.summary.model_dump(mode="python", exclude_none=True) if r.summary else None,
        "by_place": dict(by_place(r.jobs)),
        "by_team": dict(by_team(r.jobs)),
        "jobs": [_job(job, index, r) for job in r.jobs],
        "left_out": dict(r.left_out),
        "closest": [{"title": t, "site": site} for t, site in r.near],
        "per_site": {
            s.source: {
                "read": s.read,
                "matched": s.matched,
                "total": s.total,
                "pages": s.pages,
                "unread": list(s.unread),
            }
            for s in r.sources
        },
        "sources": sources,
        "posting_reads": [
            {"site": c.source, "url": c.url, "status": c.status, "reason": c.reason}
            for c in r.posting_reads
        ],
        "notes": list(r.notes),
    }
    return _exact_json(data)
