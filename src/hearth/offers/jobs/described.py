"""What a posting's whole description shows: the asked features and kind words, and the years of
experience it asks. Board feeds carry the description; a job site's posting page read for a row
gives it too. A listing's text alone never makes a feature "without" (jobs/analysis.py)."""

from typing import Any

from hearth.offers.jobs.contracts import JobQuery
from hearth.offers.jobs.levels import asked_kinds, experience_years, has_kind
from hearth.offers.jobs.series import matching_query
from hearth.offers.jobs.text import shows


def whole(text: str, q: JobQuery) -> dict[str, Any]:
    """The posting fields a whole description sets; none for an empty one."""
    if not text:
        return {}
    wanted = (*matching_query(q).features, *asked_kinds(q.query))
    found = tuple(f for f in wanted if shows(f, [text]) or has_kind(f, [text]))
    return {"described": True, "found": found, "experience": experience_years(text)}
