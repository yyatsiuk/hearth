"""The join, the closed-posting rule, the place and pay checks and the summary numbers."""

from datetime import date
from decimal import Decimal

from tests.unit.jobs.fixtures import TODAY, pay, posting, query

from hearth.offers.jobs.analysis import check, ordered, summary
from hearth.offers.jobs.join import join
from hearth.offers.jobs.places import fit


def test_a_board_posting_and_its_aggregator_copy_are_one_job_board_first() -> None:
    board = posting(
        "greenhouse",
        "Lead Software Engineer, Billing",
        "Kestrel Analytics",
        "Denver, CO | Boston, MA",
        own=True,
    )
    copy = posting(
        "indeed",
        "Lead Software Engineer - Billing",
        "Kestrel Analytics, PBC",
        "Denver, CO",
        pay=pay(300000, 400000),
    )
    other_city = posting(
        "builtin", "Lead Software Engineer, Billing", "Kestrel Analytics", "London, UK"
    )
    (job, alone) = join([copy, board, other_city])
    assert [p.source for p in job] == ["greenhouse", "indeed"]
    assert [p.source for p in alone] == ["builtin"]


def test_when_in_doubt_listings_stay_apart() -> None:
    first = posting(
        "greenhouse", "Software Engineer", "Acme", "Austin, TX", own=True, ident="greenhouse:1"
    )
    second = posting(
        "greenhouse",
        "Software Engineer",
        "Acme",
        "Austin, TX | Dallas, TX",
        own=True,
        ident="greenhouse:2",
    )
    aggregator = posting("indeed", "Software Engineer", "Acme", "Austin, TX")
    jobs = join([first, second, aggregator])
    # Two board postings could take the copy: it joins neither.
    assert len(jobs) == 3
    no_employer = posting("indeed", "Software Engineer", "", "Austin, TX")
    assert len(join([no_employer, posting("builtin", "Software Engineer", "", "Austin, TX")])) == 2


def test_the_federal_search_card_and_its_announcement_join_by_number() -> None:
    card = posting(
        "usajobs",
        "IT Specialist",
        "Treasury",
        "Washington, District of Columbia",
        ident="usajobs:7",
    )
    record = posting(
        "usajobs_api",
        "IT SPECIALIST (INFOSEC)",
        "Treasury",
        "Washington, DC",
        ident="usajobs:7",
        own=True,
    )
    (job,) = join([card, record])
    assert [p.source for p in job] == ["usajobs_api", "usajobs"]


def test_closed_expired_or_past_closing_postings_are_dropped_and_counted() -> None:
    q = query("IT specialist", "Washington, DC")
    groups = join(
        [
            posting(
                "usajobs_api",
                "IT Specialist",
                "A",
                "Washington, DC",
                closed="USAJOBS says job closed",
                own=True,
            ),
            posting("usajobs", "IT Specialist", "B", "Washington, DC", closes=date(2026, 11, 25)),
            posting(
                "indeed", "IT Specialist", "C", "Washington, DC", closed="Indeed marks it expired"
            ),
            posting("usajobs", "IT Specialist", "D", "Washington, DC", closes=TODAY),
        ]
    )
    jobs = {j.postings[0].employer: j for j in check(q, groups, TODAY)}
    assert {e: j.status for e, j in jobs.items()} == {
        "A": "closed",
        "B": "closed",
        "C": "closed",
        "D": "match",
    }
    assert jobs["C"].reason == "closed or gone"


def test_a_closed_announcement_closes_the_open_search_card_it_joins() -> None:
    q = query("IT specialist", "Washington, DC")
    card = posting("usajobs", "IT Specialist", "A", "Washington, DC", ident="usajobs:1")
    record = posting(
        "usajobs_api",
        "IT Specialist",
        "A",
        "Washington, DC",
        ident="usajobs:1",
        closed="USAJOBS says job closed",
    )
    (job,) = check(q, join([card, record]), TODAY)
    assert job.status == "closed"


def test_place_fit_with_and_without_a_radius() -> None:
    sf = query(where="San Francisco, CA").place
    assert fit(sf, None, (("San Francisco", "CA"),), False) == "in"
    assert fit(sf, None, (("Oakland", "CA"),), False) == "out"
    assert fit(sf, 25, (("Oakland", "CA"),), False) == "in"
    assert fit(sf, None, (), True) == "remote"
    assert fit(sf, None, (), False) == "unknown"
    assert fit(query(where="remote").place, None, (("Austin", "TX"),), True) == "in"
    assert fit(query(where="CA").place, None, (("Oakland", "CA"),), False) == "in"


def test_pay_floor_counts_unstated_pay_apart_and_compares_hourly_at_2080_hours() -> None:
    q = query("product designer", "remote", min_pay=Decimal(150000))
    rows = [
        posting("indeed", "Product Designer", "A", "Remote", remote=True, pay=pay(140000, 170000)),
        posting("indeed", "Product Designer", "B", "Remote", remote=True, pay=pay(60, 70, "hour")),
        posting("indeed", "Product Designer", "C", "Remote", remote=True, pay=pay(90000, 120000)),
        posting("indeed", "Product Designer", "D", "Remote", remote=True),
    ]
    jobs = check(q, join(rows), TODAY)
    assert [(j.status, j.reason) for j in jobs] == [
        ("match", None),
        ("out", "pay below the floor"),
        ("out", "pay below the floor"),
        ("out", "pay not stated"),
    ]


def test_features_dates_and_the_employer_board_rule() -> None:
    q = query("software engineer", "Denver, CO", employer="Kestrel Analytics", features=("lead",))
    board = posting(
        "greenhouse", "Lead Software Engineer", "Kestrel Analytics", "Denver, CO", own=True
    )
    stale = posting("indeed", "Lead Software Engineer, Old Team", "Kestrel Analytics", "Denver, CO")
    junior = posting(
        "greenhouse",
        "Software Engineer",
        "Kestrel Analytics",
        "Denver, CO",
        own=True,
        described=True,
    )
    jobs = check(q, join([board, stale, junior]), TODAY, board=True)
    assert [j.reason for j in jobs] == [None, "without lead", "not on the employer's board"]
    dated = query("software engineer", start=date(2026, 11, 1))
    late = posting("indeed", "Software Engineer", "A", "Austin, TX", posted=date(2026, 10, 1))
    undated = posting("builtin", "Software Engineer", "B", "Austin, TX")
    assert [j.reason for j in check(dated, join([late, undated]), TODAY)] == [
        "posted before the start date",
        "date not stated",
    ]


def test_summary_numbers_and_the_two_sorts() -> None:
    q = query("data engineer", sort="pay")
    rows = [
        posting(
            "indeed",
            "Data Engineer",
            "A",
            "Austin, TX",
            pay=pay(100000, 140000),
            posted=date(2026, 11, 1),
        ),
        posting(
            "indeed",
            "Data Engineer",
            "B",
            "Austin, TX",
            pay=pay(50, 60, "hour"),
            posted=date(2026, 11, 20),
        ),
        posting(
            "indeed",
            "Data Engineer",
            "C",
            "Austin, TX",
            pay=pay(160000, 200000),
            posted=date(2026, 10, 2),
        ),
        posting("indeed", "Data Engineer", "D", "Austin, TX", posted=date(2026, 11, 25)),
    ]
    jobs = check(q, join(rows), TODAY)
    s = summary(jobs)
    assert s is not None and (s.count, s.with_pay) == (4, 3)
    # Midpoints: 120,000; 114,400 (55 an hour); 180,000.
    assert (s.median, s.low_quartile, s.high_quartile) == (120000, 117200, 150000)
    assert (s.newest, s.oldest) == (date(2026, 11, 25), date(2026, 10, 2))
    assert [j.postings[0].employer for j in ordered(q, jobs)] == ["C", "A", "B", "D"]
    newest = ordered(query("data engineer"), jobs)
    assert [j.postings[0].employer for j in newest] == ["D", "B", "A", "C"]
