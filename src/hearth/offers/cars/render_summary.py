"""A model's asking-price summary over the same sample a car search reads."""

from hashlib import blake2s

from hearth.offers.cars.analysis.ask_summary import ask_summary, trim_group, year_group
from hearth.offers.cars.contracts import CarQuery, Report
from hearth.offers.cars.marketplaces.summary import source_lines
from hearth.offers.cars.model_variants import base_note
from hearth.offers.cars.render_text import _text
from hearth.output.reply_text import _delimiters


def summary_reply(report: Report, q: CarQuery) -> str:
    """The summary line by year for a year range, else by trim, then the sources read."""
    ranged = q.years is not None and q.years[0] != q.years[1]
    summary = (
        ask_summary(report.rows, group=year_group, label="year")
        if ranged
        else ask_summary(report.rows, group=trim_group, label="trim")
    )
    unchecked = sum(any(c.field == "unchecked_bound" for c in r.claims) for r in report.rows)
    lines = [
        _text(summary) if summary else "No asking price in bounds on these reads.",
        *source_lines(report, base_note(q.model) if q.model else None),
    ]
    if unchecked:
        lines.insert(1, f"{unchecked:,} more cars with an unchecked bound are not counted.")
    body = "\n".join(lines)
    token = blake2s(body.encode(), digest_size=16).hexdigest()
    opening, closing = _delimiters("car source observations", token)
    return "\n".join((opening, body, closing))
