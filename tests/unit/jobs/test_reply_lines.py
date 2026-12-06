"""Source lines, failure lines, the pay floor's label and order, and a board feed over 5 MB."""

import json
import re
from decimal import Decimal

import pytest
from tests.unit.jobs.fixtures import STAMP, TODAY, page, pay, posting, query

from hearth.offers.cars.contracts import Coverage
from hearth.offers.jobs.analysis import check, ordered, summary
from hearth.offers.jobs.contracts import JobReport, Posting
from hearth.offers.jobs.lines import source_lines
from hearth.offers.jobs.pages import Found
from hearth.offers.jobs.render import render
from hearth.offers.jobs.sites import boards
from hearth.offers.jobs.sources import ORDER
from hearth.request_context import FEED_CAP_LIMIT, feed_cap, larger_feed

_SIGN_IN = "Indeed sends further pages to its sign-in page"


def _rows(source: str, count: int) -> tuple[Posting, ...]:
    return tuple(posting(source, f"Engineer {n}", "Acme", "Austin, TX") for n in range(count))


def _failed(source: str, reason: str, status: str = "error") -> Coverage:
    url = f"https://www.{source}.com/search?page=9"
    return Coverage(source=source, url=url, read_at=STAMP, status=status, reason=reason)


def test_source_lines_count_from_one_place_and_say_what_was_not_read() -> None:
    found = {
        "indeed": [Found(_rows("indeed", 8), total=5)],
        "simplyhired": [Found(_rows("simplyhired", 3), total=40, next_url="x")],
        "builtin": [Found(_rows("builtin", 2), total=None, stop=_SIGN_IN)],
    }
    coverage = [_failed("simplyhired", "Read reached its deadline.")]
    lines = {s.source: s for s in source_lines(found, coverage, [], ORDER, {"builtin": "caps"})}
    assert (lines["indeed"].read, lines["indeed"].total) == (8, None)  # never "8 of 5"
    assert lines["simplyhired"].unread == ("page 2 not read: read reached its deadline",)
    assert lines["builtin"].unread == (f"page 2 not read: {_SIGN_IN}", "page 2 not read: caps")


def _report(**fields: object) -> JobReport:
    values: dict[str, object] = {
        "query": query("software engineer", "Austin, TX"),
        "read": 0,
        "distinct": 0,
        "matched": 0,
        "with_pay": 0,
        "jobs": (),
        "summary": None,
        "left_out": (),
        "sources": (),
        "coverage": (),
    }
    return JobReport.model_validate({**values, **fields})


def test_a_failure_line_only_for_a_source_that_gave_no_rows_and_one_line_without_a_board() -> None:
    found = {"indeed": [Found(_rows("indeed", 4), total=900, stop=_SIGN_IN)]}
    late = _failed("indeed", "The site sent this read to another address.")
    boards_404 = [
        Coverage(
            source=key,
            url=f"https://{key}.example.com/acme",
            read_at=STAMP,
            status="not_found",
            reason="No board for this employer here (HTTP 404).",
        )
        for key in ("greenhouse", "ashby", "lever", "smartrecruiters")
    ]
    broken = _failed("builtin", "Read failed: timeout.")
    text = render(
        _report(
            query=query("software engineer", "Austin, TX", employer="Costco"),
            sources=source_lines(found, [late], [], ORDER, {}),
            coverage=(*boards_404, late, broken),
        )
    )
    assert "Indeed 4 of 900 read, 0 matched; page 2 not read: the site sent" in text
    assert "Failed · Built In (Read failed: timeout)" in text and "Failed · Indeed" not in text
    assert "No board · Costco's own board is on none of the systems hearth reads" in text
    assert "(Greenhouse, Ashby, Lever, SmartRecruiters)" in text
    assert "Greenhouse board (no board" not in text


def test_ranges_starting_below_the_floor_say_so_and_come_last_with_the_sort_named() -> None:
    q = query("software engineer", "Austin, TX", min_pay=Decimal(150000), sort="pay")
    wide = posting("indeed", "Software Engineer A", "Acme", "Austin, TX", pay=pay(120000, 260000))
    whole = posting("indeed", "Software Engineer B", "Beta", "Austin, TX", pay=pay(160000, 180000))
    below = posting("indeed", "Software Engineer C", "Gamma", "Austin, TX", pay=pay(90000, 140000))
    jobs = check(q, [(wide,), (whole,), (below,)], TODAY)
    matching = ordered(q, [j for j in jobs if j.status == "match"])
    assert [j.postings[0].title[-1] for j in matching] == ["B", "A"]
    text = render(_report(query=q, jobs=matching, matched=2, with_pay=2, summary=summary(matching)))
    assert "pay figures rest on 2 · sorted by the top of the stated range" in text.splitlines()[0]
    assert "$120,000 - $260,000 a year · range starts at $120,000" in text
    assert "Software Engineer B" in text.splitlines()[2]


@pytest.mark.slow
def test_a_board_feed_over_five_megabytes_parses_and_the_larger_cap_is_bounded() -> None:
    blurb = "Build things. " * 1100  # about 15 KB a posting, as one large board measured
    jobs = [
        {
            "id": f"j{n}",
            "title": f"Software Engineer {n}",
            "jobUrl": f"https://jobs.ashbyhq.com/acme/j{n}",
            "location": "San Francisco",
            "descriptionPlain": blurb
            + ("The base salary range is $200,000 - $250,000." if n == 1 else ""),
        }
        for n in range(400)
    ]
    data = {"jobs": jobs}
    assert len(json.dumps(data)) > 5 * 1024 * 1024
    found = boards.ashby(
        page("ashby", "https://api.ashbyhq.com/posting-api/job-board/acme", data=data), query()
    )
    assert len(found.rows) == 400 and found.total == 400
    assert found.rows[1].pay is not None and found.rows[1].pay.low == Decimal(200000)
    with larger_feed(100 * 1024 * 1024):
        assert feed_cap.get() == FEED_CAP_LIMIT
    assert feed_cap.get() is None


def test_past_the_first_rows_each_match_takes_one_line_under_the_size_cap() -> None:
    q = query("software engineer", limit=20)
    found = [
        posting(
            "greenhouse",
            f"Lead Software Engineer, Team {n}",
            "Kestrel Analytics",
            "Denver, CO | Boston, MA",
            own=True,
            pay=pay(300000, 400000),
            posted=TODAY,
        )
        for n in range(97)
    ]
    jobs = ordered(q, check(q, [(r,) for r in found], TODAY))
    text = render(_report(query=q, jobs=jobs, matched=97, with_pay=97, summary=summary(jobs)))
    numbered = [line for line in text.splitlines() if re.match(r"\d+\. ", line)]
    assert len(text) <= 6000 and len(numbered) > 20
    assert (
        numbered[5].startswith("6. Lead Software Engineer, Team") and " · <https://" in numbered[5]
    )
    assert f"{97 - len(numbered)} more matching postings in the JSON reply." in text
