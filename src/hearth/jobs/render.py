"""The job reply: a header, a summary, one row per posting and the source lines; or JSON."""

from typing import Any

from hearth.cars.contracts import _exact_json
from hearth.jobs import analysis
from hearth.jobs.contracts import Job, JobReport, Summary
from hearth.jobs.pay import yearly_text
from hearth.jobs.sources import SOURCES

_FAILED = {"refused": "Refused", "paywall": "Refused", "error": "Failed"}


def name(source: str) -> str:
    return SOURCES[source].name if source in SOURCES else source


def _header(r: JobReport) -> str:
    return (
        f"{r.query.label}: {r.read} postings read, {r.distinct} distinct, "
        f"{r.matched} match, {r.with_pay} of them state pay"
    )


def _summary(s: Summary) -> str:
    parts = [f"{s.count} matching", f"{s.with_pay} state pay"]
    if s.median is not None:
        spread = ""
        if s.low_quartile is not None and s.high_quartile is not None:
            spread = (
                f", middle half {yearly_text(s.low_quartile)} to {yearly_text(s.high_quartile)}"
            )
        parts.append(f"median {yearly_text(s.median)} a year{spread} (midpoints of stated ranges)")
    if s.newest is not None and s.oldest is not None:
        parts.append(f"newest {s.newest}, oldest {s.oldest}")
    return "Summary · " + " · ".join(parts)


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


def _row(index: int, job: Job) -> str:
    head = job.postings[0]
    stated = analysis.pay(job)
    by = next((p.source for p in job.postings if p.pay is stated), head.source)
    pay = f"{stated.text} ({name(by)})" if stated and by != head.source else None
    pay = pay or (stated.text if stated else "pay not stated")
    grade = next((p.grade for p in job.postings if p.grade), None)
    day, closing = analysis.posted(job), analysis.closes(job)
    employer = next((p.employer for p in job.postings if p.employer), "employer not stated")
    fields = [
        head.title,
        employer,
        _place(job),
        pay,
        grade,
        f"posted {day}" if day else "date not stated",
        f"closes {closing}" if closing else None,
    ]
    links = [f"<{head.url}>"]
    links.extend(f"also {name(p.source)} <{p.url}>" for p in job.postings[1:] if p.url != head.url)
    return f"{index}. " + " · ".join(f for f in fields if f) + " · " + " · ".join(links)


def _sources(r: JobReport) -> list[str]:
    read = []
    for s in (s for s in r.sources if s.read):
        total = f" of {s.total:,}" if s.total is not None else ""
        pages = f" ({s.pages} pages)" if s.pages > 1 else ""
        read.append(f"{name(s.source)} {s.read}{total} read{pages}, {s.matched} matched")
    seen = {s.source for s in r.sources if s.read}
    empty: list[str] = []
    failed: dict[str, list[str]] = {}
    for c in r.coverage:
        if c.status in _FAILED:
            reason = c.reason.rstrip(".")
            failed.setdefault(_FAILED[c.status], []).append(f"{name(c.source)} ({reason})")
        elif c.status in {"empty", "not_found"} and c.source not in seen:
            empty.append(f"{name(c.source)} ({c.reason.rstrip('.').casefold()})")
    lines = ["Sources · " + " · ".join(read)] if read else []
    if empty:
        lines.append("Nothing from · " + ", ".join(dict.fromkeys(empty)))
    lines.extend(f"{label} · {', '.join(items)}" for label, items in failed.items())
    return lines


def render(r: JobReport) -> str:
    lines = [_header(r)]
    if r.summary is None:
        lines.append(f"No posting matched {r.query.label} in the sources read.")
    else:
        lines.append(_summary(r.summary))
        shown = r.jobs[: r.query.limit]
        lines.extend(_row(i, job) for i, job in enumerate(shown, 1))
        if len(r.jobs) > len(shown):
            lines.append(f"{len(r.jobs) - len(shown)} more matching postings in the JSON reply.")
    if r.left_out:
        lines.append("Left out · " + ", ".join(f"{n} {reason}" for reason, n in r.left_out))
    lines.extend(_sources(r))
    lines.extend(f"Note · {note}" for note in r.notes)
    return "\n".join(lines)


def _link(site: str, url: str, src: int | None, own: bool) -> dict[str, Any]:
    return {"site": site, "url": url, "src": src, **({"own": True} if own else {})}


def _job(job: Job, index: dict[str, int]) -> dict[str, Any]:
    stated = analysis.pay(job)
    fields: dict[str, Any] = {
        "title": job.postings[0].title,
        "employer": next((p.employer for p in job.postings if p.employer), None),
        "place": _place(job),
        "remote": any(p.remote for p in job.postings) or None,
        "pay": stated.text if stated else None,
        "pay_low": stated.low if stated else None,
        "pay_high": stated.high if stated else None,
        "pay_period": stated.period if stated else None,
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
        "jobs": [_job(job, index) for job in r.jobs],
        "left_out": dict(r.left_out),
        "per_site": {
            s.source: {"read": s.read, "matched": s.matched, "total": s.total, "pages": s.pages}
            for s in r.sources
        },
        "sources": sources,
        "notes": list(r.notes),
    }
    return _exact_json(data)
