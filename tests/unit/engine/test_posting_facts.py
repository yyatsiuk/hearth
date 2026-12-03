import json
from datetime import UTC, datetime

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, ScrapeOptions
from hearth.output.document import render_document

URL = "https://jobs.example-board.com/job/staff-backend-engineer/12401179"
READ = datetime(2026, 11, 27, 3, 40, tzinfo=UTC)
END = "*Posting facts from this page's own"
SIMILAR = (
    "<h2>Similar Jobs</h2><h3><a href='/job/1'>Supply Chain Specialist</a></h3>"
    "<p>Los Angeles, CA, USA</p><p>100K-130K Annually</p>"
)


def read(html: str, url: str = URL) -> Document:
    raw = RawResource(url, url, 200, {}, html.encode(), READ)
    return from_snapshot(layout_free_snapshot(raw), ScrapeOptions())


def ld(*items: object) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps(i)}</script>' for i in items)


def page(head: str, body: str) -> str:
    return f"<html><head><title>Job</title>{head}</head><body><main>{body}</main></body></html>"


def block(doc: Document) -> str:
    return doc.markdown.partition(END)[0] if END in doc.markdown else ""


POSTING = {
    "@type": "JobPosting",
    "title": "Staff Backend Engineer, Agent Infrastructure",
    "hiringOrganization": {"@type": "Organization", "name": "Airbyte"},
    "jobLocation": {
        "@type": "Place",
        "address": {"addressLocality": "San Francisco", "addressRegion": "California"},
    },
    "employmentType": "FULL_TIME",
    "baseSalary": {
        "currency": "USD",
        "value": {"minValue": 250000, "maxValue": 280000, "unitText": "YEAR"},
    },
    "datePosted": "2026-11-21",
    "validThrough": "2026-12-21",
    "applicationContact": {"name": "Pat Recruiter", "email": "pat@example.com"},
}
HEAD = (
    "<h1>Staff Backend Engineer, Agent Infrastructure</h1><p>Posted 6 Days Ago</p>"
    "<p>San Francisco, CA, USA</p><p>Hybrid</p><p>250K-280K Annually</p>"
    "<h2>The Role</h2><p>" + "Build production infrastructure for AI agents. " * 12 + "</p>"
)


def test_a_posting_states_its_own_facts_and_never_another_jobs() -> None:
    doc = read(page(ld(POSTING), HEAD + SIMILAR))
    facts = block(doc)
    assert facts.startswith("**Job posting** Staff Backend Engineer, Agent Infrastructure\n")
    assert "- **Employer** Airbyte" in facts
    assert "- **Place** San Francisco, California" in facts
    assert "- **Employment type** Full time" in facts
    assert "- **Pay** USD 250,000-280,000 a year (the page's data; its head block agrees)" in facts
    assert "- **Posted** 2026-11-21" in facts and "- **Valid through** 2026-12-21" in facts
    assert "100K" not in facts and "Pat" not in facts and "example.com" not in facts
    assert "posting_expired" not in doc.diagnostics.warnings


def test_an_overview_panel_gives_pay_grade_and_dates_without_changing_the_body() -> None:
    federal = {
        "@type": "JobPosting",
        "title": "Supervisory IT Specialist",
        "hiringOrganization": "Office of the Chief Information Officer",
        "baseSalary": {"currency": "USD", "value": {"value": 169279.0, "unitText": "YEAR"}},
        "datePosted": "11/24/2026",
        "validThrough": "2026-12-01",
    }
    panel = (
        "<aside><h2>Overview</h2><div>Open 11/24/2026 to 12/01/2026</div><dl>"
        "<dt>Salary</dt><dd>$169,279 - $197,200 per year</dd>"
        "<dt>Pay scale &amp; grade</dt><dd>GS 15 Promotion potential 15 Learn more about pay "
        "scale and grade</dd><dt>Work schedule</dt><dd>Full-time</dd>"
        "<dt>Agency contact</dt><dd>pat@example.com</dd></dl></aside>"
    )
    body = "<h1>Supervisory IT Specialist</h1><h2>Summary</h2><p>This position leads cloud.</p>"
    html = page(ld(federal), body).replace("</main>", "</main>" + panel)
    doc = read(html, "https://www.usajobs.example/job/894055300")
    facts = block(doc)
    assert "- **Pay** $169,279 - $197,200 per year (the page's Overview: Salary)" in facts
    assert "- **Pay** USD 169,279 a year (the page's data)" in facts
    assert "- **Pay scale and grade** GS 15" in facts
    assert "- **Open** 2026-11-24 to 2026-12-01 (the page's Overview)" in facts
    assert "- **Work schedule** Full-time" in facts
    assert "example.com" not in facts
    body_text = doc.markdown.partition(END)[2]
    assert "This position leads cloud." in body_text and "Pay scale" not in body_text


def test_an_expired_posting_says_so_first_and_in_the_status() -> None:
    html = page(
        "",
        "<p>The job you are trying to view has expired. Please perform a new search.</p>"
        "<h1>RN Residency New Graduate Nurse</h1><ul><li>Ascension</li><li>Austin, TX</li></ul>"
        "<h2>Job Details</h2><ul><li>Full-time</li></ul>",
    )
    doc = read(html, "https://www.simplyhired.example/job/IwLFhlNFw0UD31T4")
    facts = block(doc)
    assert facts.startswith("**Job posting, expired** RN Residency New Graduate Nurse\n")
    assert "- **Status** The job you are trying to view has expired." in facts
    assert "posting_expired" in doc.diagnostics.warnings
    assert "Posting expired: the page says" in render_document(doc, 30_000)
    lapsed = {**POSTING, "validThrough": "2026-10-01"}
    assert "**Job posting, expired**" in block(read(page(ld(lapsed), HEAD)))


def test_several_ranges_are_each_their_own_line_never_merged() -> None:
    expedia = {
        **POSTING,
        "title": "Senior Software Engineer",
        "baseSalary": {
            "currency": "USD",
            "value": {"minValue": 184500, "maxValue": 295000, "unitText": "YEAR"},
        },
    }
    body = (
        "<h1>Senior Software Engineer</h1><h2>Job Details</h2><ul><li>Full-time</li>"
        "<li>$184,500 - $295,000 a year</li></ul><h2>Full Job Description</h2>"
        "<p>The total cash range for this position in Seattle is $184,500.00 to $258,000.00. "
        "Employees in this role have the potential to increase their pay up to $295,000.00, "
        "which is the top of the range, based on sustained performance in the role.</p>"
    )
    facts = block(read(page(ld(expedia), body + SIMILAR)))
    assert "- **Pay** USD 184,500-295,000 a year (the page's data; its head block agrees)" in facts
    assert (
        '- **Pay, as the posting writes it** "The total cash range for this position in '
        'Seattle is $184,500.00 to $258,000.00."'
    ) in facts
    assert "up to $295,000.00, which is the top of the range" in facts
    assert "100K" not in facts


def test_a_relative_posted_label_becomes_a_date_from_the_reads_own_time() -> None:
    posting = {k: v for k, v in POSTING.items() if k != "datePosted"}
    facts = block(read(page(ld(posting), HEAD)))
    assert '- **Posted** 2026-11-21 (the page says "Posted 6 Days Ago" on 2026-11-27)' in facts


def test_pages_that_are_not_a_single_posting_get_no_block() -> None:
    article = page(
        ld({"@type": "NewsArticle", "headline": "What engineers earn"}),
        "<h1>What engineers earn</h1><p>The average salary is $120,000 a year.</p>",
    )
    many = page(ld(POSTING, {**POSTING, "title": "Data Engineer"}), "<h1>Jobs at Airbyte</h1>")
    careers = page(ld({"@type": "FAQPage"}), "<h1>Careers</h1><p>Join us.</p>")
    for html in (article, many, careers):
        assert "Job posting" not in read(html, "https://www.example-board.com/careers").markdown
    shop = {"@type": "Restaurant", "name": "Ramen House", "telephone": "(206) 555-0100"}
    assert read(page(ld(shop), "<h1>Ramen House</h1>")).markdown.startswith("**Place** Ramen House")
