"""Matching what a person means: short forms, a federal series, close matches, near misses."""

from tests.unit.jobs.fixtures import TODAY, posting, query

from hearth.offers.jobs.analysis import check
from hearth.offers.jobs.near import closest
from hearth.offers.jobs.series import matching_query, query_series
from hearth.offers.jobs.text import missing_word, title_matches, words


def test_nursing_short_forms_fold_both_ways() -> None:
    asked = ("new grad registered nurse", "registered nurse new graduate", "nurse residency")
    titles = (
        "New Grad RN Resident Epilepsy Monitoring",
        "RN Residency Program - Med Surg",
        "Graduate Nurse - Women's Services",
        "Registered Nurse New Graduate Residency ICU",
    )
    assert all(title_matches(a, t) for a in asked for t in titles)
    assert not title_matches("new grad RN", "Registered Nurse - Med/Surg")
    # "Resident" means a new graduate only beside a nurse.
    assert words("Resident Engineer") == ("resident", "engineer")
    assert "newgrad" not in words("RN to care for our residents; must be a local resident")


def test_engineer_and_manager_short_forms() -> None:
    assert title_matches("senior software engineer", "Sr. SWE, Payments")
    assert title_matches("SWE", "Software Engineer II")
    assert title_matches("product PM", "Senior Product Manager")
    # PM alone could be product, project or program: it stays PM.
    assert not title_matches("PM", "Product Manager")
    assert not title_matches("technical program manager", "Technical PM")


def test_a_four_digit_series_in_the_query_is_matched_as_a_feature() -> None:
    q = query("IT specialist 2210", "Washington, DC")
    assert query_series(q) == "2210"
    asked = matching_query(q)
    assert asked == query("IT specialist", "Washington, DC", features=["2210"])
    assert query_series(query("IT specialist 2210", employer="Acme")) is None
    assert query_series(query("engineer 2400")) is None  # no series is numbered above 2299
    assert matching_query(query("2210")) == query("2210")  # nothing would be left to match


def test_a_close_match_holds_all_title_words_but_one_and_the_other_in_its_text() -> None:
    assert missing_word("new grad registered nurse", "Registered Nurse - Med Surg") == "newgrad"
    assert missing_word("new grad registered nurse", "Patient Care Technician") is None
    assert missing_word("nurse", "Registered Nurse") is None
    q = query("senior backend engineer", "Austin, TX", limit=3)
    exact = posting("indeed", "Senior Backend Engineer", "Acme", "Austin, TX")
    close = posting("indeed", "Senior Engineer - Payments", "Beta", "Austin, TX", text="Backend")
    other = posting("indeed", "Senior Engineer - Data", "Gamma", "Austin, TX", text="Not backend")
    jobs = check(q, [(exact,), (close,), (other,)], TODAY)
    assert [(j.status, j.close) for j in jobs] == [
        ("match", False),
        ("match", True),
        ("out", False),
    ]
    # Enough title matches: close matches are not taken.
    full = check(query("senior backend engineer", limit=1), [(exact,), (close,)], TODAY)
    assert [j.status for j in full] == ["match", "out"]
    # A level word is never the word a close match lacks (run 3: nine contract roles).
    lacking = posting("indeed", "Backend Engineer", "Delta", "Austin, TX", text="Senior team")
    assert check(q, [(lacking,)], TODAY)[0].reason == "other titles"


def test_with_no_match_the_titles_sharing_most_words_are_named() -> None:
    titles = ("Barista", "Underwater Welder", "Basket Weaver Assistant", "Weaver, Looms")
    read = [(posting("indeed", t, "Acme", "Boise, ID"),) for t in titles]
    jobs = check(query("zzqx underwater basket weaver", "Boise, ID"), read, TODAY)
    named = closest("zzqx underwater basket weaver", jobs)
    # Only titles that hold the head noun, "weaver", are named.
    assert [title for title, _ in named] == ["Basket Weaver Assistant", "Weaver, Looms"]
    assert all(source == "indeed" for _, source in named)
