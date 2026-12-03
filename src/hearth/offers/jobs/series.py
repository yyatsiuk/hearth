"""A four-digit federal occupational series typed in the query ("IT specialist 2210").

No title carries its series: "IT specialist 2210" matched 0 of 24 postings read on
2026-11-26 while USAJOBS listed 24 for it. Federal series are numbered 0006 to 2299, so a
four-digit number in that span, in a query without an employer, is matched as a feature (in
the posting's title, its card text, its series or its grade) rather than as a title word.
A feature is found wherever a title word is, so nothing a title match found is lost; the
announcement API is asked for that series, and the reply names it as a series only when the
API lists postings for it.
"""

import re

from hearth.offers.jobs.contracts import JobQuery

_FOUR = re.compile(r"\d{4}")
_HIGHEST = 2299


def query_series(q: JobQuery) -> str | None:
    """The query word that may be a federal series, or None."""
    if q.employer:
        return None
    return next(
        (w for w in q.query.split() if _FOUR.fullmatch(w) and 1 <= int(w) <= _HIGHEST), None
    )


def matching_query(q: JobQuery) -> JobQuery:
    """The query with its series moved from the title words to the features."""
    code = query_series(q)
    rest = " ".join(w for w in q.query.split() if w != code)
    if code is None or not rest:
        return q
    features = q.features if code in q.features else (*q.features, code)
    return q.model_copy(update={"query": rest, "features": features})
