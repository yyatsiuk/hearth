"""One posting seen on several sites is one job.

Two listings join when a source names them by the same number (the USAJOBS search page and
its announcement API), or when the employer, the title and a place agree: the employer and
title after folding legal suffixes, punctuation and common spellings, and the place by a
shared city or by both being remote. When a listing could join two jobs, or would put two
listings of one site in one job, it stays apart: when in doubt, do not join.
"""

from collections.abc import Sequence

from hearth.offers.jobs.contracts import Posting
from hearth.offers.jobs.places import City, cities, same_city
from hearth.offers.jobs.sources import ORDER
from hearth.offers.jobs.text import employer_key, title_key


def _order(posting: Posting) -> tuple[int, int]:
    return (0 if posting.own else 1, ORDER.get(posting.source, 99))


def _places_agree(left: Posting, right: Posting) -> bool:
    mine: tuple[City, ...] = cities(left.place)
    theirs: tuple[City, ...] = cities(right.place)
    if mine and theirs:
        return any(same_city(a, b) for a in mine for b in theirs)
    return not mine and not theirs and left.remote and right.remote


def _agrees(job: list[Posting], posting: Posting) -> bool:
    if any(p.source == posting.source for p in job):
        return False
    employer = employer_key(posting.employer)
    title = title_key(posting.title)
    return bool(employer) and any(
        employer_key(p.employer) == employer
        and title_key(p.title) == title
        and _places_agree(p, posting)
        for p in job
    )


def join(postings: Sequence[Posting]) -> tuple[tuple[Posting, ...], ...]:
    """Distinct jobs, each with its listings in link order: the employer's own first."""
    jobs: list[list[Posting]] = []
    numbered: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    for posting in sorted(postings, key=_order):
        if (posting.source, posting.url) in seen:
            continue  # a second page can repeat a card of the first
        seen.add((posting.source, posting.url))
        index = numbered.get(posting.ident or "")
        if index is None:
            matches = [i for i, job in enumerate(jobs) if _agrees(job, posting)]
            index = matches[0] if len(matches) == 1 else None
        if index is None:
            jobs.append([posting])
            index = len(jobs) - 1
        else:
            jobs[index].append(posting)
        if posting.ident:
            numbered.setdefault(posting.ident, index)
    return tuple(tuple(sorted(job, key=_order)) for job in jobs)
