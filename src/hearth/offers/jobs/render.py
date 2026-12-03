"""The job reply: a header, a summary, one row per posting and the source lines; or JSON."""

from collections import Counter
from typing import Any

from hearth.offers.cars.contracts import _exact_json
from hearth.offers.jobs import analysis, rows
from hearth.offers.jobs.breakdown import by_place, by_team
from hearth.offers.jobs.contracts import Job, JobReport, Summary
from hearth.offers.jobs.levels import head_noun
from hearth.offers.jobs.listing_links import links
from hearth.offers.jobs.pay import yearly_text
from hearth.offers.jobs.posting_apply import CLOSED
from hearth.offers.jobs.rows import name
from hearth.offers.jobs.sources import BOARD_ORDER

_FAILED = {"refused": "Refused", "paywall": "Refused", "error": "Failed"}
_SORTED = " · sorted by the top of the stated range"
# Rows in full, then one line each up to the reply's size: at --limit 20 a reply stays under
# about 6,000 characters (measured on a large employer board;
# docs/DESIGN.md section 8, Job postings).
_FULL = 5
_CAP = 6000


def _rested(r: JobReport) -> str:
    s = r.summary
    if s is None or not r.with_pay:
        return ""
    apart = ", ".join(f"{n} {why}" for why, n in s.apart)
    return f", pay figures rest on {s.rested_on}" + (f" ({apart})" if apart else "")


def _header(r: JobReport) -> str:
    close = f" ({r.close} close)" if r.close else ""
    closed = dict(r.left_out).get(CLOSED)
    read = ""
    if r.described is not None:
        done, judged = r.described
        read = f"; descriptions read for {done} of {judged}, the rest judged on listing text alone"
    return (
        f"{r.query.label}: {r.read} postings read, {r.distinct} distinct, "
        f"{r.matched} match{close}, {r.with_pay} of them state pay"
        + _rested(r)
        + (f", {closed} closed when read" if closed else "")
        + (_SORTED if r.query.sort == "pay" else "")
        + read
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
    parts_from = [f"{r.pay_read} from the posting itself"] if r.pay_read else []
    if r.pay_same:
        parts_from.append(f"{r.pay_same} from a posting with the same figures")
    own = f" ({', '.join(parts_from)})" if parts_from else ""
    parts = [f"{s.count} matching", f"{s.with_pay} state pay{own}"]
    if s.median is not None:
        spread = ""
        if s.low_quartile is not None and s.high_quartile is not None:
            spread = (
                f", middle half {yearly_text(s.low_quartile)} to {yearly_text(s.high_quartile)}"
            )
        parts.append(f"median {yearly_text(s.median)} a year{spread} (midpoints of stated ranges)")
    if s.contract is not None:
        parts.append(f"contract or per diem apart: {s.contract[0]} at {s.contract[1]}")
    if s.newest is not None and s.oldest is not None:
        parts.append(f"newest {s.newest}, oldest {s.oldest}")
    return "Summary · " + " · ".join((*parts, *_breakdown(r)))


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
    stated = sum(1 for c in r.posting_reads if c.reason == "States pay.")
    line = f"Posting pages read · {len(r.posting_reads)}, {stated} state pay"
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


def _near(r: JobReport) -> list[str]:
    if r.near:
        near = " · ".join(f"{title} ({name(source)})" for title, source in r.near)
        return [f"Closest titles read · {near}"]
    noun = head_noun(r.query.query)
    return [f'Closest titles read · none holds "{noun}"'] if noun else []


def _rows(r: JobReport, room: int) -> list[str]:
    """Rows in full, then one line each while the reply stays under its size."""
    full = min(r.query.limit, _FULL)
    lines = [rows.full(i, job, r.query) for i, job in enumerate(r.jobs[:full], 1)]
    used = sum(len(line) + 1 for line in lines)
    shown = len(lines)
    if r.query.limit > _FULL:
        for i, job in enumerate(r.jobs[full:], full + 1):
            line = rows.compact(i, job, r.query)
            if used + len(line) + 1 > room:
                break
            lines.append(line)
            used, shown = used + len(line) + 1, shown + 1
    if len(r.jobs) > shown:
        lines.append(f"{len(r.jobs) - shown} more matching postings in the JSON reply.")
    return lines


def render(r: JobReport) -> str:
    head = [_header(r)]
    if r.summary is None:
        head.extend([f"No posting matched {r.query.label} in the sources read.", *_near(r)])
    else:
        head.append(_summary(r.summary, r))
    tail = []
    if r.left_out:
        tail.append("Left out · " + ", ".join(f"{n} {reason}" for reason, n in r.left_out))
    tail.extend(_sources(r))
    tail.extend(f"Note · {note}" for note in r.notes)
    # Room is kept for the line that counts the rows left for the JSON reply.
    room = _CAP - sum(len(line) + 1 for line in (*head, *tail)) - 60
    body = _rows(r, room) if r.summary is not None else []
    return "\n".join((*head, *body, *tail))


def _link(site: str, url: str, src: int | None, own: bool) -> dict[str, Any]:
    return {"site": site, "url": url, "src": src, **({"own": True} if own else {})}


def _job(job: Job, index: dict[str, int], r: JobReport) -> dict[str, Any]:
    stated = analysis.pay(job)
    fields: dict[str, Any] = {
        "title": job.postings[0].title,
        "close": job.close or None,
        "employer": next((p.employer for p in job.postings if p.employer), None),
        "place": rows.place(job),
        "remote": any(p.remote for p in job.postings) or None,
        "pay": stated.text if stated else None,
        "pay_low": stated.low if stated else None,
        "pay_high": stated.high if stated else None,
        "pay_period": stated.period if stated else None,
        "pay_from": "posting" if stated and stated.from_posting else None,
        "pay_basis": stated.basis if stated else None,
        "pay_ceiling": stated.ceiling if stated else None,
        "pay_ranges": list(stated.several) if stated and stated.several else None,
        "age_days": job.age_days,
        "range_starts_at": analysis.floor_start(r.query, job),
        "grade": next((p.grade for p in job.postings if p.grade), None),
        "posted": analysis.posted(job),
        "closes": analysis.closes(job),
        "links": [
            _link(site, url, index.get(p.ref.url), site == "employer" or p.own)
            for site, url, p in links(job)
        ],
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
