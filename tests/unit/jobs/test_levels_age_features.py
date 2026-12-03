"""Level words required, experience against first-job queries, old rows marked, "not known"."""

from datetime import date, timedelta

from tests.unit.jobs.fixtures import TODAY, posting, query

from hearth.offers.jobs.analysis import check, ordered
from hearth.offers.jobs.levels import experience_years, head_noun
from hearth.offers.jobs.near import closest
from hearth.offers.jobs.places import destination, fit
from hearth.offers.jobs.posting_apply import settle
from hearth.offers.jobs.posting_pay import Body


def test_a_close_match_never_lacks_the_level_word_and_first_jobs_take_no_experience() -> None:
    q = query("new graduate registered nurse", "Austin, TX", limit=5)
    resident = posting("indeed", "New Grad RN Resident - ICU", "St. David's", "Austin, TX")
    contract = posting(
        "simplyhired",
        "Registered Nurse (RN) - ED - Local Contract",
        "HealthTrust",
        "Austin, TX",
        text="From new graduate nursing programs to per diem jobs",
    )
    asks = posting(
        "indeed",
        "New Graduate RN - Med Surg",
        "Ascension",
        "Austin, TX",
        text="Minimum of 1 year acute care experience in a hospital setting",
    )
    jobs = check(q, [(resident,), (contract,), (asks,)], TODAY)
    assert [(j.status, j.reason, j.close) for j in jobs] == [
        ("match", None, False),
        ("out", "other titles", False),
        ("out", "asks for experience", False),
    ]
    assert experience_years("3+ years of experience with Java") == 3
    assert experience_years("Two years of related experience") == 2
    assert experience_years("No experience needed") is None


def test_kind_words_may_be_in_the_listing_types_and_closest_titles_share_the_head_noun() -> None:
    q = query("warehouse associate part time", "Oakland, CA")
    typed = posting("indeed", "Warehouse Associate", "Acme", "Oakland, CA", text="Part-time")
    full = posting("indeed", "Warehouse Associate", "Beta", "Oakland, CA", text="Full-time")
    jobs = check(q, [(typed,), (full,)], TODAY)
    assert [j.status for j in jobs] == ["match", "out"]
    assert head_noun("Costco warehouse associate") == "associate"
    unrelated = [
        (posting("indeed", t, "X", "Oakland, CA"),)
        for t in ("Preschool Teacher Wanted", "Behavior Support Professional")
    ]
    near_q = query("Costco warehouse associate", "Oakland, CA")
    assert closest(near_q.query, check(near_q, unrelated, TODAY)) == ()


def test_rows_older_than_90_days_are_marked_and_come_after_current_ones() -> None:
    q = query("software engineer", sort="pay")
    old = posting(
        "indeed", "Software Engineer A", "Acme", "Austin, TX", posted=TODAY - timedelta(days=200)
    )
    new = posting("indeed", "Software Engineer B", "Beta", "Austin, TX", posted=date(2026, 11, 20))
    jobs = check(q, [(old,), (new,)], TODAY)
    assert [j.age_days for j in jobs] == [200, 6]
    assert [j.postings[0].employer for j in ordered(q, jobs)] == ["Beta", "Acme"]


def test_a_feature_not_in_a_listing_whose_description_was_not_read_is_not_known() -> None:
    q = query("software engineer", "Redmond, WA", features=["sponsorship"])
    listing = posting("indeed", "Software Engineer", "Microsoft", "Redmond, WA", text="Azure")
    board = posting(
        "greenhouse", "Software Engineer II", "Acme", "Redmond, WA", own=True, described=True
    )
    sponsor = posting(
        "greenhouse",
        "Software Engineer III",
        "Acme",
        "Redmond, WA",
        own=True,
        described=True,
        found=("sponsorship",),
    )
    jobs = check(q, [(listing,), (board,), (sponsor,)], TODAY)
    assert [j.reason for j in jobs] == [
        "sponsorship not known (description not read)",
        "without sponsorship",
        None,
    ]


def test_a_city_or_remote_destination_takes_both() -> None:
    place = destination("San Francisco, CA or remote")
    assert (place.city, place.state, place.remote) == ("San Francisco", "CA", True)
    assert place.label == "San Francisco, CA or remote"
    assert fit(place, 25, (), True) == "in"
    assert fit(place, 25, (("San Francisco", "CA"),), False) == "in"
    assert fit(place, 25, (("New York", "NY"),), False) == "out"
    assert destination("remote").remote and destination("remote").city is None


def test_a_read_page_settles_a_feature_its_listing_did_not_show() -> None:
    q = query("software engineer", "Redmond, WA", features=["sponsorship"])
    says = posting("simplyhired", "Software Engineer", "Acme", "Redmond, WA")
    silent = posting("simplyhired", "Software Engineer II", "Acme", "Redmond, WA")
    jobs = check(q, [(says,), (silent,)], TODAY)
    bodies = {
        f"feature|{jobs[0].key}": Body(text="We offer visa sponsorship for this role."),
        f"feature|{jobs[1].key}": Body(text="Equal opportunity employer."),
    }
    assert [j.reason for j in settle(jobs, bodies, q, TODAY)] == [None, "without sponsorship"]
