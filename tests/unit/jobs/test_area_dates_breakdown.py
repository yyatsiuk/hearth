"""A city's area, posted dates that disagree, and the breakdown by place and team."""

from datetime import date

from tests.unit.jobs.fixtures import TODAY, posting, query

from hearth.offers.jobs.analysis import check, dates_apart, ordered
from hearth.offers.jobs.breakdown import by_place, by_team
from hearth.offers.jobs.join import join
from hearth.offers.jobs.places import cities, miles


def test_a_city_takes_postings_within_25_miles_unless_radius_is_zero() -> None:
    q = query("software engineer", "Seattle, WA", employer="Microsoft")
    assert q.area_mi == 25 and "within 25 mi of Seattle, WA" in q.label
    redmond = posting("indeed", "Software Engineer", "Microsoft", "Redmond, WA")
    olympia = posting("indeed", "Software Engineer II", "Microsoft", "Olympia, WA")
    jobs = check(q, [(redmond,), (olympia,)], TODAY)
    assert [(j.status, j.reason) for j in jobs] == [("match", None), ("out", "elsewhere")]
    alone = query("software engineer", "Seattle, WA", employer="Microsoft", radius_mi=0)
    assert alone.area_mi == 0 and alone.label.endswith("Seattle, WA")
    assert check(alone, [(redmond,)], TODAY)[0].reason == "elsewhere"
    distance = miles(cities("Redmond, WA"), ("Seattle", "WA"))
    assert distance is not None and 10 < distance < 20
    assert miles(cities("Seattle, WA"), ("Seattle", "WA")) == 0


def test_dates_more_than_14_days_apart_are_both_shown_and_the_board_date_sorts() -> None:
    q = query("senior backend engineer", "San Francisco, CA")
    board = posting(
        "greenhouse",
        "Senior Backend Engineer",
        "Cresta",
        "San Francisco, CA",
        own=True,
        posted=date(2026, 3, 1),
    )
    site = posting(
        "builtin",
        "Senior Backend Engineer",
        "Cresta",
        "San Francisco, CA",
        posted=date(2026, 11, 21),
    )
    fresh = posting("indeed", "Senior Backend Engineer", "Other", "San Francisco, CA", posted=TODAY)
    jobs = check(q, join([site, board, fresh]), TODAY)
    cresta = next(j for j in jobs if j.postings[0].employer == "Cresta")
    assert dates_apart(cresta) == (
        (date(2026, 3, 1), "greenhouse"),
        (date(2026, 11, 21), "builtin"),
    )
    assert [j.postings[0].employer for j in ordered(q, jobs)] == ["Other", "Cresta"]
    near = posting(
        "builtin",
        "Senior Backend Engineer",
        "Cresta",
        "San Francisco, CA",
        posted=date(2026, 3, 10),
    )
    (close,) = check(q, join([board, near]), TODAY)
    assert dates_apart(close) == ()


def test_the_breakdown_counts_each_place_a_posting_names_and_its_team() -> None:
    q = query("software engineer")
    rows = [
        posting(
            "greenhouse",
            "Software Engineer A",
            "Acme",
            "San Francisco, CA | New York City, NY",
            own=True,
            team="Infrastructure",
        ),
        posting(
            "greenhouse",
            "Software Engineer B",
            "Acme",
            "San Francisco, CA",
            own=True,
            team="Infrastructure",
        ),
        posting(
            "greenhouse",
            "Software Engineer C",
            "Acme",
            "Remote",
            remote=True,
            own=True,
            team="Product",
        ),
        posting("greenhouse", "Software Engineer D", "Acme", "Seattle, WA", own=True),
    ]
    jobs = check(q, [(r,) for r in rows], TODAY)
    assert by_place(jobs) == (
        ("San Francisco, CA", 2),
        ("New York City, NY", 1),
        ("Remote", 1),
        ("Seattle, WA", 1),
    )
    assert by_team(jobs) == (("Infrastructure", 2), ("Product", 1))
    assert by_team(jobs[3:]) == ()
