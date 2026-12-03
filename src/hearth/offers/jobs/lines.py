"""One line per source: how many postings were read of how many it states, and what was not.

Both numbers come from here and only here. "Indeed 8 of 5 read" (2026-11-26) was a stated
count below the cards on the page, so a stated count smaller than what was read is not shown.
A further page that failed after the first gave rows is said on that source's line ("page 2
not read: timeout"), not as a failure of the source.
"""

from collections import Counter
from collections.abc import Mapping, Sequence

from hearth.offers.cars.contracts import Coverage
from hearth.offers.jobs.contracts import Job, SourceLine
from hearth.offers.jobs.pages import Found

_UNREAD = frozenset(("error", "refused", "paywall"))


def _why(reason: str) -> str:
    text = reason.removeprefix("Read failed: ").rstrip(".")
    return text[:1].lower() + text[1:]


def _unread(key: str, pages: Sequence[Found], coverage: Sequence[Coverage]) -> list[str]:
    failed = [c for c in coverage if c.source == key and c.status in _UNREAD]
    notes = [f"page {len(pages) + i} not read: {_why(c.reason)}" for i, c in enumerate(failed, 1)]
    last = pages[-1]
    if last.stop and not failed:
        notes.append(f"page {len(pages) + 1} not read: {last.stop}")
    return notes


def source_lines(
    found: Mapping[str, Sequence[Found]],
    coverage: Sequence[Coverage],
    matching: Sequence[Job],
    order: Mapping[str, int],
    waiting: Mapping[str, str],
    extra: Mapping[str, Sequence[str]] | None = None,
) -> tuple[SourceLine, ...]:
    """`waiting` names sources whose next page was left unread and why; `extra`, other parts."""
    matched = Counter(p.source for job in matching for p in job.postings)
    lines = []
    for key in sorted(found, key=lambda k: order.get(k, 99)):
        pages = found[key]
        read = len({p.url for f in pages for p in f.rows})
        stated = pages[0].total
        unread = _unread(key, pages, coverage)
        if key in waiting:
            unread.append(f"page {len(pages) + 1} not read: {waiting[key]}")
        unread.extend((extra or {}).get(key, ()))
        lines.append(
            SourceLine(
                source=key,
                read=read,
                matched=matched[key],
                total=stated if stated is not None and stated >= read else None,
                pages=len(pages),
                unread=tuple(unread),
            )
        )
    return tuple(lines)
