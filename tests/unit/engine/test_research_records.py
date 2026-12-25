"""Small synthetic publisher payloads, including the ambiguous and missing cases."""

import asyncio
import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from hearth.config import hearth_home
from hearth.engine.adapters import official, ownership, package_stats, patents, research_access
from hearth.engine.adapters.capture import AdapterCapture
from hearth.engine.adapters.cooldown import EndpointCooldown
from hearth.engine.adapters.official_queries import Record
from hearth.engine.adapters.official_urls import target
from hearth.engine.direct.client import RawResource
from hearth.models import ScrapeOptions
from hearth.output.render import render_document
from hearth.reading.focus import focused
from hearth.request_context import current_job

STAMP = datetime(2024, 6, 3, tzinfo=UTC)


def raw(url: str, body: object) -> RawResource:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return RawResource(url, url, 200, {}, data, STAMP)


def record(url: str, body: object) -> str:
    match = target(url)
    assert match and target(match.endpoint) == match
    return official.parse(url, (raw(match.endpoint, body),), ScrapeOptions()).markdown


def test_doi_resolves_one_work_and_counts_zero() -> None:
    text = record(
        "https://doi.org/10.1234/example",
        {
            "id": "https://openalex.org/W123",
            "title": "Example paper",
            "doi": "https://doi.org/10.1234/example",
            "publication_date": "2023-01-01",
            "cited_by_count": 0,
            "updated_date": "2024-05-12",
        },
    )
    assert "0 citations" in text and "OpenAlex" in text and "2024-06-03" in text


def test_author_search_disambiguates_by_institution_and_index() -> None:
    text = record(
        "https://openalex.org/authors?search=Alex+Example",
        {
            "results": [
                {
                    "id": "https://openalex.org/A123",
                    "display_name": "Alex Example",
                    "summary_stats": {"h_index": 11},
                    "last_known_institutions": [{"display_name": "Example U"}],
                }
            ]
        },
    )
    assert all(s in text for s in ("A123", "h-index 11", "Example U", "OpenAlex", "2024-06-03"))


def test_list_keeps_alternate_version_counts_separate() -> None:
    rows = [
        {
            "id": f"https://openalex.org/W{i}",
            "title": "One Study",
            "type": kind,
            "publication_date": "2022-01-02",
            "cited_by_count": count,
            "authorships": [
                {"author": {"id": "https://openalex.org/A1", "display_name": "A. Lee"}}
            ],
        }
        for i, kind, count in [(1, "article", 87), (2, "preprint", 13)]
    ]
    text = record(
        "https://api.openalex.org/works?filter=title.search:study&sort=cited_by_count:desc",
        {"results": rows},
    )
    assert text.count("One Study") == 1 and "87 citations" in text and "13 citations" in text


def test_arxiv_listing_uses_v1_date_and_labels_cross_list() -> None:
    url = "https://export.arxiv.org/api/query?search_query=cat%3Acs.CL+AND+abs%3Amemory&sortBy=submittedDate&sortOrder=descending&max_results=5"
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:x="http://arxiv.org/schemas/atom">
    <entry><id>http://arxiv.org/abs/2401.00001v2</id><title>One result</title>
    <author><name>A. Lee</name></author><published>2024-01-01T12:00:00Z</published>
    <updated>2024-06-01T00:00:00Z</updated><x:primary_category term="cs.LG"/></entry></feed>"""
    text = record(url, atom)
    assert all(s in text for s in ("2024-01-01", "cs.LG", "A. Lee", "2401.00001v2"))


def test_isbn_identifies_edition_without_inventing_contents() -> None:
    body = {
        "ISBN:9780131103627": {
            "title": "A Small Book",
            "publish_date": "Spring 1988",
            "publishers": [{"name": "Example Press"}],
            "table_of_contents": [{"title": "One chapter"}],
        }
    }
    url = "https://openlibrary.org/search?isbn=9780131103627"
    assert target(url) == target("https://openlibrary.org/search?q=isbn%3A9780131103627")
    text = record(url, body)
    assert all(s in text for s in ("One chapter", "Spring 1988", "Example Press", "2024-06-03"))
    del body["ISBN:9780131103627"]["table_of_contents"]
    assert "Contents not supplied" in record(url, body)
    assert "No matching edition" in record(url, {})
    mismatch = raw(url, {"ISBN:9780000000000": {"title": "Other book"}})
    assert official.parse(url, (mismatch,), ScrapeOptions()).status == "error"


def test_ownership_xml_keeps_amendment_and_derivative_transaction() -> None:
    url = "https://www.sec.gov/Archives/edgar/data/123/000000012324000001/xslF345X06/form4.xml"
    xml = b"""<ownershipDocument><documentType>4/A</documentType>
    <periodOfReport>2024-01-02</periodOfReport>
    <issuer><issuerCik>123</issuerCik>
    <issuerName>Example Co</issuerName></issuer>
    <reportingOwner><reportingOwnerId><rptOwnerName>A Lee</rptOwnerName>
    </reportingOwnerId></reportingOwner>
    <derivativeTable><derivativeTransaction><securityTitle><value>Option</value></securityTitle>
    <transactionDate><value>2024-01-02</value></transactionDate>
    <transactionCoding><transactionCode>M</transactionCode>
    </transactionCoding><transactionAmounts><transactionShares><value>30</value></transactionShares>
    <transactionPricePerShare><value>0</value></transactionPricePerShare>
    </transactionAmounts></derivativeTransaction>
    </derivativeTable></ownershipDocument>"""
    text = record(url, xml)
    assert all(s in text for s in ("4/A", "amendment", "A Lee", "2024-01-02", "30", "Option", "M"))


def test_npm_search_includes_index_date_and_weekly_count() -> None:
    text = record(
        "https://www.npmjs.com/search?q=example",
        {
            "objects": [
                {
                    "package": {
                        "name": "example",
                        "version": "1.0.2",
                        "date": "2024-05-20",
                        "license": "MIT",
                        "links": {"repository": "https://example.org/repo"},
                    },
                    "updated": "2024-06-01",
                    "downloads": {"weekly": 42},
                }
            ]
        },
    )
    assert all(s in text for s in ("1.0.2", "2024-05-20", "MIT", "42", "2024-06-01"))


def test_pypi_exact_release_uses_first_upload_and_spdx() -> None:

    url = "https://pypi.org/pypi/example/json"
    body = {
        "info": {
            "name": "example",
            "version": "2",
            "description": "read me",
            "license_expression": "MIT",
        },
        "urls": [
            {"upload_time_iso_8601": "2024-01-05T00:00:00Z"},
            {"upload_time_iso_8601": "2024-01-03T00:00:00Z"},
        ],
    }
    text = AdapterCapture("pypi_record", url, (raw(url, body),)).parse(ScrapeOptions()).markdown
    assert all(s in text for s in ("MIT", "2024-01-03", "2024-06-03"))


@pytest.mark.parametrize("kind", ["pypi_record", "pypi"])
@pytest.mark.parametrize("requirement", [">=3.11,<4", None])
def test_release_field_lookup_uses_registry_values_even_when_readme_disagrees(
    kind: str, requirement: str | None
) -> None:
    url = "https://pypi.org/project/example/"
    metadata = "https://pypi.org/pypi/example/json"
    body = {
        "info": {
            "name": "example",
            "version": "2.0",
            "description": "Install: the old build requires Python 3.6.",
            "requires_python": requirement,
        },
        "urls": [{"upload_time_iso_8601": "2024-01-03T11:00:00Z"}],
    }
    doc = AdapterCapture(kind, url, (raw(metadata, body),)).parse(ScrapeOptions())
    assert "Install: the old build" in doc.markdown
    field = "Requires-Python: " + (requirement or "not supplied")
    assert field in doc.markdown
    for query in (
        "latest version Requires: Python",
        "Requires-Python",
        "requires_python",
        "What is the Requires-Python for example?",
        "What Python version does example require?",
    ):
        reply = render_document(doc, query=query)
        assert field in reply
        assert "3.6" not in reply
    assert "Latest version: 2.0" in render_document(doc, query="latest version Requires: Python")
    date_reply = render_document(doc, query="release date")
    assert "2024-01-03T11:00:00Z" in date_reply and "3.6" not in date_reply
    assert "old build" in render_document(
        doc, query="What Python version did the old build require?"
    )
    manifest = AdapterCapture(kind, metadata, (raw(metadata, body),))
    with focused("latest version Requires: Python", 1000):
        native = manifest.parse(ScrapeOptions())
    native_reply = render_document(native, query="latest version Requires: Python")
    assert field in native_reply and "Latest version: 2.0" in native_reply
    assert "old build" not in native_reply


def test_ep_patent_distinguishes_filing_date_and_applicant_and_keeps_whole_first_claim() -> None:
    url = "https://data.epo.org/publication-server/rest/v1.2/publication-dates/20240110/patents/EP1234567NWA1/document.xml"
    body = b"""<ep-patent-document country="EP" doc-number="1234567" kind="A1" date-publ="20240110">
    <SDOBI><B200><B220><date>20210701</date></B220></B200>
    <B540><B541>en</B541><B542>Test spindle</B542></B540>
    <B710><B711><snm>Test Applicant</snm></B711></B710></SDOBI>
    <claims lang="en"><claim num="0001">
    <claim-text>A spindle <b>with teeth</b> and a handle.</claim-text>
    </claim>
    <claim num="0002"><claim-text>A second claim</claim-text>
    </claim>
    </claims></ep-patent-document>"""
    text = record(url, body)
    assert all(
        x in text for x in ("2021-07-01", "Test Applicant", "A spindle with teeth and a handle.")
    )
    assert "A second claim" not in text


def test_search_form_preserves_field_meaning_and_archive_selection() -> None:

    url = (
        "https://arxiv.org/search/advanced?advanced=1&terms-0-field=abstract&terms-0-term=memory"
        "&classification-computer_science=y&classification-physics_archives=all"
        "&classification-include_cross_list=include&order=-submitted_date_first&size=25"
    )
    match = target(url)
    assert match
    params = parse_qs(urlsplit(match.endpoint).query)
    assert params["search_query"] == ["(cat:cs.*) AND abs:memory"]
    assert params["sortBy"] == ["submittedDate"]
    assert not target(url.replace("=include&", "=exclude&"))
    assert not target(url + "&date-filter_by=past_12")


def test_npm_period_wins_and_a_stale_search_row_never_changes_the_release() -> None:
    url = "https://registry.npmjs.org/example/latest"
    release = raw(url, {"name": "example", "version": "2.0.0", "license": "MIT"})
    week = raw(
        "https://api.npmjs.org/downloads/point/last-week/example",
        {"package": "example", "start": "2024-05-26", "end": "2024-06-01", "downloads": 0},
    )
    row = {"name": "example", "version": "1.0.0", "license": "ISC", "date": "2023-01-01"}

    def read() -> str:
        search = raw(
            "https://registry.npmjs.org/-/v1/search?text=example",
            {"objects": [{"package": row, "downloads": {"weekly": 98}}]},
        )
        return (
            AdapterCapture("npm_record", url, (release, search, week))
            .parse(ScrapeOptions())
            .markdown
        )

    text = read()
    assert "MIT" in text and "ISC" not in text and "2023-01-01" not in text
    row.update(version="2.0.0", license="MIT", date="2024-06-02")
    text = read()
    assert all(value in text for value in ["2024-06-02", "2024-05-26", "Weekly downloads: 0"])
    assert "Weekly downloads: 98" not in text


def test_index_author_without_institutions_does_not_hide_other_matches() -> None:
    text = record(
        "https://api.openalex.org/authors?search=Smith",
        {
            "results": [
                {
                    "id": "https://openalex.org/A1",
                    "display_name": "A Smith",
                    "summary_stats": {"h_index": 0},
                    "last_known_institutions": None,
                },
                {
                    "id": "https://openalex.org/A2",
                    "display_name": "B Smith",
                    "summary_stats": {"h_index": 23},
                    "last_known_institutions": [{"display_name": "North U"}],
                },
            ]
        },
    )
    assert "h-index 0" in text and "h-index 23" in text and "North U" in text


def test_grant_proprietor_and_application_owner_have_distinct_labels() -> None:
    url = "https://data.epo.org/publication-server/rest/v1.2/publication-dates/20240110/patents/EP1234567NWB1/document.xml"
    body = b"""<ep-patent-document country="EP" doc-number="1234567" kind="B1" date-publ="20240110">
      <B220><date>20210202</date></B220><B730><B731><snm>Example Works</snm></B731></B730>
      <claims lang="fr"><claim num="0001">Premiere.</claim></claims>
      <claims lang="en"><claim num="0001">First.</claim></claims></ep-patent-document>"""
    text = record(url, body)
    assert "Proprietor at grant: Example Works" in text and "Claim 1 (en): First." in text


def test_book_and_patent_lookup_decline_bulk_reads() -> None:

    patent = target("https://data.epo.org/linked-data/data/publication/EP/1234567/A1/-")
    assert patent and not research_access.on_demand_only(patent)
    token = current_job.set("crawl")
    try:
        assert research_access.on_demand_only(patent)
    finally:
        current_job.reset(token)


def test_ownership_unsafe_primary_document_cannot_change_the_archive_host() -> None:

    row = {
        "form": ["4/A", "4"],
        "accessionNumber": ["0000000123-24-000002", "0000000123-24-000001"],
        "filingDate": ["2024-06-01", "2024-05-01"],
        "primaryDocument": ["https://example.org/form4.xml", "xslF345X06/report.xml"],
    }
    issuer = Record(
        "ownership", "0000000123", "https://data.sec.gov/submissions/CIK0000000123.json"
    )
    data = json.dumps({"name": "Sample", "cik": 123, "filings": {"recent": row}}).encode()
    _, filings = ownership.recent(issuer, data, "4")
    assert filings[0].endpoint.endswith("0000000123-24-000002-index.htm")
    assert filings[1].endpoint.endswith("/report.xml")
    summary = ownership.listing(issuer, data, "4", {}, 1)
    assert any("amendment" in f for f in summary.fields)
    assert any("unavailable" in f for f in summary.fields)
    assert any("1 of 2" in f for f in summary.fields)


def test_safe_patent_search_filter_does_not_pass_through_unrelated_sparql() -> None:

    query = (
        patents._QUERY.replace("APPLICANT", "Example Works")
        .replace("START", "2023-01-01")
        .replace("END", "2023-05-01")
        .replace("TOPIC", "spindle")
    )
    url = "https://data.epo.org/linked-data/query?"
    match = target(url + urlencode({"query": query}))
    assert match and match.kind == "ep_search" and "Example Works" in match.key
    assert target(url + urlencode({"query": query.replace("SELECT DISTINCT", "SERVICE")})) is None


def test_daily_statistics_are_reserved_before_the_request_and_survive_a_second_read() -> None:

    hearth_home().mkdir(parents=True, exist_ok=True)
    url = "https://pypistats.org/api/packages/example/recent?period=week"
    assert package_stats._daily(url) is None
    reserved = package_stats._daily(url)
    assert reserved and reserved[1] == b""
    package_stats._daily(url, b"download data")
    assert package_stats._daily(url) == (reserved[0], b"download data")


@pytest.mark.parametrize("one_busy", [False, True])
def test_filing_rows_share_space_without_losing_later_filings(one_busy: bool) -> None:
    url = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=123&type=4"
    match = target(url)
    assert match
    accessions = [f"0000000123-24-00000{i}" for i in (3, 2, 1)]
    entries = {
        "form": ["4", "4/A", "4"],
        "accessionNumber": accessions,
        "filingDate": ["2024-04-03", "2024-04-02", "2024-04-01"],
        "primaryDocument": ["form4.xml"] * 3,
    }
    index = raw(
        match.endpoint, {"name": "Test Company", "cik": 123, "filings": {"recent": entries}}
    )
    resources = [index]
    for i, filing in enumerate(ownership.recent(match, index.body, "4")[1]):
        security = "Common Class A ordinary shares" if one_busy else "synthetic share class " * 8
        count = (13 if i == 0 else 1) if one_busy else 20
        row = (
            f"<nonDerivativeTransaction><securityTitle><value>{security}</value>"
            "</securityTitle></nonDerivativeTransaction>"
        )
        xml = (
            f"<ownershipDocument><documentType>{filing.form}</documentType>"
            "<issuer><issuerCik>123</issuerCik><issuerName>Test</issuerName></issuer>"
            "<reportingOwner><reportingOwnerId>"
            f"<rptOwnerName>Owner {i}</rptOwnerName></reportingOwnerId></reportingOwner>"
            f"<nonDerivativeTable>{row * count}</nonDerivativeTable></ownershipDocument>"
        ).encode()
        resources.append(raw(filing.endpoint, xml))
    text = official.parse(url, tuple(resources), ScrapeOptions()).markdown
    assert all(f"Owner {i}" in text for i in range(3))
    if one_busy:
        assert text.count("Common Class A ordinary shares") == 15
    else:
        assert text.count("additional rows in the linked filing") == 3


def test_ep_publication_date_comes_from_exact_graph_uri() -> None:
    publication = "https://data.epo.org/linked-data/data/publication/EP/1234567/A1/-"
    match = target(publication)
    assert match
    query = parse_qs(urlsplit(match.endpoint).query)["query"][0]
    assert "<http://data.epo.org/linked-data/data/publication/EP/1234567/A1/->" in query
    date_record = json.dumps(
        {"results": {"bindings": [{"published": {"value": "2024-01-10"}}]}}
    ).encode()
    xml = patents.resolve(match, date_record)
    assert xml.endpoint.endswith("/20240110/patents/EP1234567NWA1/document.xml")


async def test_the_archives_index_gets_one_question_a_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    now = [0.0]
    cooldown = EndpointCooldown(clock=lambda: now[0])

    async def advance(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(asyncio, "sleep", advance)
    index = "https://web.archive.org/cdx/search/cdx?url=https%3A%2F%2Fexample.org%2F"
    copy = "https://web.archive.org/web/20261116170239if_/https://example.org/"
    for url in [index, copy, index]:
        async with cooldown.paced_endpoint(url):
            pass
    assert waits == [1.0]


async def test_xml_spacing_does_not_delay_metadata_and_arxiv_has_its_own_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[float] = []
    now = [0.0]
    cooldown = EndpointCooldown(clock=lambda: now[0])

    async def advance(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(asyncio, "sleep", advance)
    atom = "https://export.arxiv.org/api/query?id_list=2401.12345"
    xml = "https://data.epo.org/publication-server/rest/v1.2/publication-dates/example"
    for url in [atom, atom, xml, "https://data.epo.org/linked-data/query?query=example", xml]:
        async with cooldown.paced_endpoint(url):
            pass
    assert waits == [3, 9]
