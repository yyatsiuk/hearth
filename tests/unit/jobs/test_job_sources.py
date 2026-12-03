"""Each source's row parse on a small synthetic page shaped like the source's own data."""

import json
from datetime import date
from decimal import Decimal

from tests.unit.jobs.fixtures import TODAY, mosaic, page, query

from hearth.offers.jobs.analysis import check
from hearth.offers.jobs.outcome import outcome
from hearth.offers.jobs.reader import same_site
from hearth.offers.jobs.rows import compact, full
from hearth.offers.jobs.sites import boards, builtin, indeed, smartrecruiters, usajobs
from hearth.offers.jobs.sources import SOURCES

_INDEED = "https://www.indeed.com/jobs?q=senior+backend+engineer&l=San+Francisco%2C+CA"


def test_indeed_cards_keep_stated_pay_and_flag_expired_postings() -> None:
    card = {
        "jobkey": "abc123",
        "displayTitle": "Senior Backend Engineer",
        "company": "Example Co",
        "formattedLocation": "Hybrid work in San Francisco, CA",
        "salarySnippet": {"text": "$180,000 - $240,000 a year", "source": "EXTRACTION"},
        "createDate": 1795219200000,
        "pubDate": 1748840400000,
        "snippet": "<ul><li>Build <b>AI</b> services</li></ul>",
    }
    estimated = {**card, "jobkey": "def456", "expired": True}
    estimated["salarySnippet"] = {"text": "Estimated $150K a year", "source": "ESTIMATE"}
    found = indeed.indeed(page("indeed", _INDEED, scripts=(mosaic(card, estimated),)), query())
    first, second = found.rows
    assert first.url == "https://www.indeed.com/viewjob?jk=abc123"
    assert first.pay is not None and first.pay.high == Decimal(240000)
    assert first.posted == date(2026, 11, 21)  # createDate: the age the page shows
    assert "AI" in first.text and first.closed is None
    assert second.pay is None and second.closed == "Indeed marks it expired"
    # Indeed answers its further pages with its sign-in page: they are not asked.
    assert found.total == 120 and found.next_url is None and "sign-in" in str(found.stop)


def test_simplyhired_reads_next_data_and_the_next_cursor() -> None:
    props = {
        "jobs": [
            {
                "jobKey": "K1",
                "title": "Senior Backend Engineer",
                "company": "Yendo",
                "location": "San Francisco, CA",
                "salaryInfo": "$170,000 - $220,000 a year",
                "dateOnIndeed": 1785357158723,
                "remoteAttributes": ["Remote"],
                "requirements": ["Python"],
            }
        ],
        "resultCount": 449,
        "currentPageNumber": 1,
        "pageCursors": {"2": "CUR2"},
    }
    script = ({"id": "__NEXT_DATA__"}, json.dumps({"props": {"pageProps": props}}))
    url = "https://www.simplyhired.com/search?q=x&l=San+Francisco%2C+CA"
    found = indeed.simplyhired(page("simplyhired", url, scripts=(script,)), query())
    (row,) = found.rows
    assert row.remote and row.pay is not None and row.pay.low == Decimal(170000)
    assert "Python" in row.text and found.total == 449
    assert found.next_url == url + "&cursor=CUR2"


_BUILTIN_MD = """# Top Tech Jobs

[Affirm](https://builtin.com/company/affirm)

## [Senior Software Engineer, Backend \\(Payments\\)](https://builtin.com/job/senior-backend/88004001)

9 Days Ago

Remote or Hybrid

94104, San Francisco, CA, USA

Easy Apply

173K-255K Annually

Senior level

[[Image: Raydar Logo]](https://builtin.com/company/raydar)

[Raydar](https://builtin.com/company/raydar)

## [Senior Backend Engineer](https://builtin.com/job/senior-backend-engineer/88004002)

15 Hours Ago

Remote

United States

Senior level
"""


def test_builtin_cards_take_the_employer_above_and_dates_from_the_tracking_call() -> None:
    tracking = (
        "logBuiltinTrackEvent('job_board_view', {'jobs':[{'id':88004001,"
        "'published_date':'2026-11-17T22:10:56','featured':false}]})"
    )
    url = "https://builtin.com/jobs?search=x&city=San+Francisco"
    found = builtin.builtin(
        page("builtin", url, markdown=_BUILTIN_MD, scripts=(({}, tracking),)), query()
    )
    first, second = found.rows
    assert (first.employer, first.title) == (
        "Affirm",
        "Senior Software Engineer, Backend (Payments)",
    )
    assert first.place == "94104, San Francisco, CA, USA" and first.remote
    assert first.pay is not None and first.pay.text == "173K-255K Annually"
    assert first.posted == date(2026, 11, 17)
    assert (second.employer, second.place, second.pay, second.posted) == (
        "Raydar",
        "United States",
        None,
        None,
    )
    assert found.next_url is None  # fewer than 25 cards: the last page


_USAJOBS_MD = """# Search results

1 \u2013 25 of 170 IT specialist jobs in Washington, DC

## [IT Specialist](https://www.usajobs.gov/job/880040003)

**Treasury, Departmental Offices** • Department of the Treasury

Washington, District of Columbia

Open 11/19/2026 to 11/27/2026

Competitive service

Starting at $143,913 Per year (GS 14)PermanentFull-time
"""


def test_usajobs_cards_read_dates_the_low_end_of_pay_and_the_grade() -> None:
    url = "https://www.usajobs.gov/search/results/?k=IT+specialist&l=Washington%2C+DC"
    found = usajobs.search(page("usajobs", url, markdown=_USAJOBS_MD), query("IT specialist"))
    (row,) = found.rows
    assert row.employer == "Treasury, Departmental Offices"
    assert row.place == "Washington, District of Columbia"
    assert (row.posted, row.closes) == (date(2026, 11, 19), date(2026, 11, 27))
    assert row.pay is not None and row.pay.open_top and row.pay.low == Decimal(143913)
    assert row.grade == "GS 14" and row.ident == "usajobs:880040003"
    assert found.total == 170 and found.next_url is None  # one card: not a full page


def test_usajobs_announcements_give_the_range_series_and_closed_status() -> None:
    item = {
        "usajobsControlNumber": 880040003,
        "positionTitle": "IT Specialist",
        "hiringAgencyName": "Treasury, Departmental Offices",
        "salaryType": "Per Year",
        "minimumSalary": 143913.0,
        "maximumSalary": 187093.0,
        "payScale": "GS",
        "minimumGrade": "14",
        "maximumGrade": "14",
        "positionOpenDate": "2026-11-19",
        "positionCloseDate": "2026-11-27",
        "positionOpeningStatus": "Accepting applications",
        "jobcategories": [{"series": "2210"}],
        "positionlocations": [
            {"positionLocationCity": "Washington", "positionLocationState": "District of Columbia"}
        ],
    }
    closed = {**item, "usajobsControlNumber": 1, "positionOpeningStatus": "Job closed"}
    url = "https://data.usajobs.gov/api/historicjoa?PositionSeries=2210"
    found = usajobs.announcements(page("usajobs_api", url, data={"data": [item, closed]}), query())
    first, second = found.rows
    assert first.pay is not None and first.pay.text == "$143,913 - $187,093 per year"
    assert first.grade == "GS 14" and "series 2210" in first.text and first.own
    assert first.ident == "usajobs:880040003" and first.closed is None
    assert second.closed == "USAJOBS says job closed"


def test_greenhouse_board_counts_every_posting_against_the_stated_total() -> None:
    job = {
        "id": 5,
        "title": "Lead Software Engineer, Billing",
        "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/5",
        "location": {"name": "San Francisco, CA | New York City, NY"},
        "first_published": "2026-11-13T10:00:00-05:00",
        "company_name": "Acme",
        "metadata": [{"name": "Location Type", "value": "Hybrid"}],
    }
    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
    found = boards.greenhouse(
        page("greenhouse", url, data={"jobs": [job], "meta": {"total": 1}}), query()
    )
    (row,) = found.rows
    assert row.own and row.pay is None and row.posted == date(2026, 11, 13)
    assert found.total == 1 and found.next_url is None
    # With `content=true`: escaped HTML whose pay sits under its label, and departments.
    described = {
        **job,
        "departments": [{"id": 1, "name": "Infrastructure"}],
        "content": "&lt;div&gt;Annual Salary:&lt;/div&gt;&lt;div&gt;&lt;span&gt;$320,000"
        "&lt;/span&gt;&lt;span&gt;&amp;mdash;&lt;/span&gt;&lt;span&gt;$485,000 USD&lt;/span&gt;",
    }
    found = boards.greenhouse(page("greenhouse", url, data={"jobs": [described]}), query())
    (row,) = found.rows
    assert row.team == "Infrastructure" and row.pay is not None
    assert (row.pay.low, row.pay.high) == (Decimal(320000), Decimal(485000))
    assert "<" not in row.text
    allowed = same_site("https://databricks.com/careers/job?gh_jid=1")
    assert allowed("https://www.databricks.com/careers/job/1")
    assert not allowed("https://jobs.example.com/databricks") and not allowed(
        "http://databricks.com/"
    )


def test_lever_pages_by_limit_and_reads_salary_ranges() -> None:
    def item(n: int) -> dict[str, object]:
        return {
            "id": f"id{n}",
            "text": "Backend Engineer",
            "hostedUrl": f"https://jobs.lever.co/acme/id{n}",
            "categories": {"location": "Austin, TX", "team": "Platform"},
            "createdAt": 1795219200000,
            "salaryRange": {
                "min": 150000,
                "max": 190000,
                "currency": "USD",
                "interval": "per-year-salary",
            },
        }

    url = "https://api.lever.co/v0/postings/acme?mode=json&limit=100"
    found = boards.lever(
        page("lever", url, data=[item(n) for n in range(100)]), query(employer="Acme")
    )
    assert len(found.rows) == 100 and found.rows[0].employer == "Acme"
    assert found.rows[0].pay is not None and found.rows[0].pay.text == "$150,000 - $190,000 a year"
    assert found.next_url == url + "&skip=100"


def test_ashby_reads_salary_components_and_skips_unlisted_postings() -> None:
    job = {
        "id": "a1",
        "title": "Product Designer",
        "jobUrl": "https://jobs.ashbyhq.com/acme/a1",
        "location": "Remote",
        "isRemote": True,
        "publishedAt": "2026-11-20T16:21:55.393+00:00",
        "compensation": {
            "summaryComponents": [
                {
                    "compensationType": "Salary",
                    "interval": "1 YEAR",
                    "currencyCode": "USD",
                    "minValue": 160000,
                    "maxValue": 200000,
                }
            ]
        },
    }
    hidden = {**job, "id": "a2", "isListed": False}
    url = "https://api.ashbyhq.com/posting-api/job-board/acme"
    found = boards.ashby(page("ashby", url, data={"jobs": [job, hidden]}), query(employer="Acme"))
    (row,) = found.rows
    assert row.remote and row.pay is not None and row.pay.high == Decimal(200000)


def test_remoteok_skips_the_terms_entry_and_unstated_pay() -> None:
    terms = {"last_updated": 1, "legal": "Please link back"}
    job = {
        "id": "9",
        "position": "Product Designer",
        "company": "Tebra",
        "location": "US Only",
        "salary_min": 0,
        "salary_max": 0,
        "date": "2026-11-20T02:00:13+00:00",
        "url": "https://remoteOK.com/remote-jobs/9",
        "tags": ["design"],
        "description": "<p>Write to jobs@example.com or call 415-555-0100.</p>",
    }
    found = boards.remoteok(
        page("remoteok", "https://remoteok.com/api?tag=design", data=[terms, job]), query()
    )
    (row,) = found.rows
    assert row.url == "https://remoteok.com/remote-jobs/9" and row.pay is None
    assert row.place == "Remote · US Only" and row.remote
    assert "@" not in row.text and "555" not in row.text  # contact details are never kept


def test_smartrecruiters_reads_its_postings_and_an_unknown_company_is_no_board() -> None:
    url = "https://api.smartrecruiters.com/v1/companies/acme/postings?limit=100"
    item = {
        "id": "7440001",
        "name": "Senior Software Engineer",
        "company": {"identifier": "Acme", "name": "Acme Inc"},
        "releasedDate": "2026-10-28T15:14:43.941Z",
        "location": {"city": "Austin", "region": "TX", "remote": False},
        "department": {"label": "Engineering"},
    }
    found = smartrecruiters.postings(
        page("smartrecruiters", url, data={"totalFound": 150, "content": [item]}), query()
    )
    (row,) = found.rows
    assert row.url == "https://jobs.smartrecruiters.com/Acme/7440001" and row.own
    assert (row.place, row.posted, row.employer) == ("Austin, TX", date(2026, 10, 28), "Acme Inc")
    assert found.total == 150 and str(found.next_url).endswith("&offset=100")
    empty = page("smartrecruiters", url, data={"totalFound": 0, "content": []})
    target, doc = empty.target, empty.doc
    gone, item_ = outcome(query(), SOURCES["smartrecruiters"], target, doc, None)
    assert gone is None and item_.status == "not_found"


def test_remote_board_respects_the_arrangement_in_the_posting() -> None:

    url = "https://remoteok.com/api?tag=dev"
    job = {
        "position": "Staff Software Engineer",
        "company": "Lantern Mill",
        "location": "Alder Cove, OR",
        "url": "https://remoteok.com/remote-jobs/1",
        "description": "<p>It is a hybrid role with expectations that you are working from "
        "our Alder Cove office at least three days per week.</p>",
    }
    remote = {
        **job,
        "url": "https://remoteok.com/remote-jobs/2",
        "description": "This is a remote role. Help our hybrid cloud team.",
    }
    q = query("staff software engineer", "remote")
    hybrid, anywhere = boards.remoteok(page("remoteok", url, data=[job, remote]), q).rows
    assert hybrid.place == "Hybrid (at least three days per week in office) · Alder Cove, OR"
    assert not hybrid.remote
    excluded, matched = check(q, [(hybrid,), (anywhere,)], TODAY)
    assert excluded.reason == "hybrid, requires office attendance" and matched.status == "match"


def test_aggregator_names_the_employer_posting_for_this_card_only() -> None:

    url = "https://careers.lanternmill.com/jobs/roster-nurse-317"
    company = "Lantern Mill"
    card = {"jobkey": "k1", "displayTitle": "Roster Nurse", "company": company, "viewJobLink": url}
    fallback = [
        "/viewjob?jk=k2",
        "https://careers.lanternmill.com/jobs",
        "https://jobs.lever.co/unrelated/123",
        "https://careers.lanternmill.com/jobs/roster-nurse-317/apply",
        "https://careers.lanternmill.com.jobs.example/jobs/317",
    ]
    others = [{**card, "jobkey": f"k{i}", "viewJobLink": u} for i, u in enumerate(fallback, 2)]
    q = query("roster nurse")
    found = indeed.indeed(page("indeed", _INDEED, scripts=(mosaic(card, *others),)), q)
    first, *rest = check(q, [(p,) for p in found.rows], TODAY)
    assert full(1, first, q).endswith(
        f"<{url}> · also Indeed <https://www.indeed.com/viewjob?jk=k1>"
    )
    assert compact(1, first, q).endswith(f"<{url}>")
    for i, other in enumerate(rest, 2):
        assert compact(i, other, q).endswith(f"<https://www.indeed.com/viewjob?jk=k{i}>")


def test_named_posting_links_stay_on_their_own_card() -> None:
    company = "Lantern Mill"
    url = "https://jobs.lever.co/lanternmill/roster-317"
    bare = {"jobkey": "k1", "displayTitle": "Roster Nurse", "company": company}
    html = f'<p><a href="{url}">View original posting</a></p>'
    other = f'<p><a href="{url}">Our other open role</a></p>'
    cards = ({**bare, "snippet": html}, {**bare, "jobkey": "k2", "snippet": other})
    found = indeed.indeed(page("indeed", _INDEED, scripts=(mosaic(*cards),)), query("roster nurse"))
    assert [p.employer_url for p in found.rows] == [url, None]
    block = (
        "[Lantern Mill](https://builtin.com/company/lantern)\n"
        "## [Night Nurse](https://builtin.com/job/night-nurse/17)\n"
        "[Lantern Mill](https://builtin.com/company/lantern)\n"
        "## [Roster Nurse](https://builtin.com/job/roster-nurse/23)\n"
        f"[View original posting]({url})"
    )
    found = builtin.builtin(page("builtin", "https://builtin.com/jobs", markdown=block), query())
    assert [p.employer_url for p in found.rows] == [None, url]


def test_remote_board_distinguishes_required_office_days_from_an_option() -> None:
    cases = (
        (
            "Hybrid · Alder Cove, OR",
            "Three days per week in the office are required.",
            "Hybrid (three days per week in office) · Alder Cove, OR",
            False,
        ),
        (
            "Alder Cove, OR",
            "This role requires three days per week in the office.",
            "Office attendance required (three days per week in office) · Alder Cove, OR",
            False,
        ),
        (
            "Alder Cove, OR",
            "Three days per week in the office are optional.",
            "Remote · Alder Cove, OR",
            True,
        ),
        (
            "Alder Cove, OR",
            "This role does not require three days per week in the office.",
            "Remote · Alder Cove, OR",
            True,
        ),
        (
            "Alder Cove, OR",
            "You can use our office three days a week to meet the hybrid team.",
            "Remote · Alder Cove, OR",
            True,
        ),
    )
    for location, description, expected, remote in cases:
        job = {
            "position": "Staff Engineer",
            "url": "https://remoteok.com/remote-jobs/1",
            "location": location,
            "description": description,
        }
        (row,) = boards.remoteok(
            page("remoteok", "https://remoteok.com/api", data=[job]), query()
        ).rows
        assert (row.place, row.remote) == (expected, remote)
