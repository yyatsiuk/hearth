"""Where the matching postings are and which teams list them: the five largest of each.

The twelve-task check (K3) asked how many of one employer's matching roles (say 40) were in
one city (say Denver) and in which departments; the reply showed 20 rows and no count. A
posting that names several cities counts once in each, so the place counts can add up to more
than the matches.
"""

from collections import Counter
from collections.abc import Sequence

from hearth.offers.jobs.contracts import Job
from hearth.offers.jobs.places import cities

_TOP = 5


def by_place(jobs: Sequence[Job]) -> tuple[tuple[str, int], ...]:
    counts: Counter[str] = Counter()
    for job in jobs:
        named = {f"{c}, {s}" for p in job.postings for c, s in cities(p.place)}
        if not named and any(p.remote for p in job.postings):
            named = {"Remote"}
        counts.update(named)
    return tuple(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:_TOP])


def by_team(jobs: Sequence[Job]) -> tuple[tuple[str, int], ...]:
    counts = Counter(
        t for job in jobs if (t := next((p.team for p in job.postings if p.team), None))
    )
    return tuple(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:_TOP])
