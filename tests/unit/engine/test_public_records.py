"""Publisher record views on small synthetic payloads: authors, trials near a place."""

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.engine.adapters import official, public_records
from hearth.engine.adapters.official_urls import target
from hearth.engine.direct.client import RawResource
from hearth.models import ScrapeOptions
from tests.unit.engine.test_research_records import record


def test_an_author_record_gives_citations_and_works_beside_the_h_index() -> None:
    text = record(
        "https://api.openalex.org/authors?search=Alex+Example&sort=cited_by_count:desc&per-page=3",
        {
            "results": [
                {
                    "id": "https://openalex.org/A1",
                    "display_name": "Alex Example",
                    "works_count": 812,
                    "cited_by_count": 954321,
                    "summary_stats": {"h_index": 231},
                }
            ]
        },
    )
    assert "h-index 231 · 954,321 citations · 812 works" in text


def test_recruiting_trials_by_distance_from_a_point_read_as_the_registry_list() -> None:
    url = (
        "https://clinicaltrials.gov/api/v2/studies?query.cond=type+1+diabetes"
        "&filter.overallStatus=RECRUITING&filter.geo=distance%2842.33855%2C-71.01825%2C50mi%29"
        "&countTotal=true&pageSize=10"
    )
    match = target(url)
    assert match is not None and match.kind == "studies"
    assert parse_qs(urlsplit(match.endpoint).query)["filter.geo"] == [
        "distance(42.33855,-71.01825,50mi)"
    ]
    study = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT01234567", "briefTitle": "A T1D study"},
            "statusModule": {"overallStatus": "RECRUITING"},
        }
    }
    text = record(url, {"studies": [study], "totalCount": 41})
    assert "41 matches" in text and "NCT01234567" in text and "RECRUITING" in text
    # Anything but a distance from a point stays the ordinary page.
    assert target(url.replace("distance%28", "polygon%28")) is None


def test_a_drug_label_names_its_labeler_and_date_and_keeps_each_section_in_short_paragraphs() -> (
    None
):
    bleeding = "5.2 Bleeding Concomitant use of drugs affecting hemostasis, such as NSAIDs. "
    item = {
        "effective_time": "20260817",
        "version": "39",
        "set_id": "e9481622-7cc6-418a-acb6-c5450daae9b0",
        "boxed_warning": ["WARNING: (A) PREMATURE DISCONTINUATION INCREASES RISK."],
        "warnings_and_cautions": [
            "5 WARNINGS 5.1 Thrombotic Events Stopping raises risk. " + bleeding * 30
        ],
        "drug_interactions": ["7 DRUG INTERACTIONS 7.3 Anticoagulants Chronic NSAID use."],
        "clinical_studies": ["14 CLINICAL STUDIES long trial text"],
        "clinical_studies_table": ["<table/>"],
        "openfda": {
            "brand_name": ["ELIQUIS"],
            "manufacturer_name": ["E.R. Squibb & Sons, L.L.C."],
            "application_number": ["NDA202155"],
            "is_original_packager": [True],
        },
    }
    url = (
        "https://api.fda.gov/drug/label.json?search=openfda.generic_name%3A%22apixaban%22"
        "&sort=effective_time%3Adesc&limit=1"
    )
    text = record(url, {"results": [item]})
    assert (
        "effective 2026-08-17 · version 39 · E.R. Squibb & Sons, L.L.C. (original packager)" in text
    )
    paragraphs = text.split("\n\n")
    warnings = [p for p in paragraphs if p.startswith("**Warnings and precautions**")]
    # A long section is several paragraphs, none much past 900 characters, and all of it kept.
    assert len(warnings) > 2 and max(map(len, warnings)) < 1000
    assert text.count("NSAIDs") == 30 and "**Drug interactions**: 7 DRUG INTERACTIONS" in text
    assert "Not in this reading: 1 other sections (clinical studies)." in text
    # Five results are a list, not the current label: the ordinary reading.
    assert target(url.replace("limit=1", "limit=5")) is None


def test_recall_reports_newest_first_with_their_count() -> None:
    url = (
        "https://api.fda.gov/drug/enforcement.json?search=report_date%3A%5B20261027+TO+20261126%5D"
        "&sort=report_date%3Adesc&limit=20"
    )
    row = {
        "report_date": "20261120",
        "classification": "Class II",
        "status": "Ongoing",
        "recalling_firm": "Example Pharma",
        "product_description": "Metformin HCl ER tablets, 500 mg",
        "reason_for_recall": "CGMP deviations",
        "recall_number": "D-0001-2027",
    }
    text = record(
        url, {"meta": {"last_updated": "2026-11-25", "results": {"total": 41}}, "results": [row]}
    )
    assert "41 matching · data updated 2026-11-25" in text
    assert "2026-11-20 · Class II · Ongoing · Example Pharma · Metformin" in text
    assert "40 more reports of this search left out." in text


def test_earthquakes_read_with_utc_times_and_say_when_the_limit_may_hide_more() -> None:
    url = (
        "https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&starttime=2026-11-19"
        "&minmagnitude=4&minlatitude=32.2&maxlatitude=42.3&minlongitude=-124.6"
        "&maxlongitude=-114.0&orderby=time&limit=1"
    )
    quake = {
        "id": "ci1",
        "properties": {
            "mag": 4.2,
            "place": "10 km N of Ridgecrest, CA",
            "time": 1795677641080,
            "status": "reviewed",
            "url": "https://earthquake.usgs.gov/earthquakes/eventpage/ci1",
        },
        "geometry": {"coordinates": [-117.6, 35.7, 8.1]},
    }
    text = record(url, {"metadata": {"generated": 1795730623000}, "features": [quake]})
    assert "M 4.2 · 2026-11-26 07:20 UTC · 10 km N of Ridgecrest, CA · depth 8.1 km" in text
    assert "1 events since 2026-11-19" in text and "there may be more" in text
    assert target(url.replace("format=geojson", "format=csv")) is None


def test_an_ecb_reference_rate_names_its_dates_and_says_it_is_not_a_quote() -> None:
    url = (
        "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A"
        "?lastNObservations=2&format=jsondata"
    )
    payload = {
        "dataSets": [
            {"series": {"0:0:0:0:0": {"observations": {"0": [1.0935, 0], "1": [1.0975, 0]}}}}
        ],
        "structure": {
            "dimensions": {
                "series": [
                    {"id": "FREQ", "values": [{"id": "D", "name": "Daily"}]},
                    {"id": "CURRENCY", "values": [{"id": "USD", "name": "US dollar"}]},
                ],
                "observation": [
                    {"id": "TIME_PERIOD", "values": [{"id": "2026-11-25"}, {"id": "2026-11-26"}]}
                ],
            },
            "attributes": {
                "series": [
                    {
                        "id": "TITLE_COMPL",
                        "values": [{"name": "ECB reference exchange rate, 2.15 pm (C.E.T.)"}],
                    }
                ]
            },
        },
    }
    text = record(url, payload)
    assert "US dollar per euro (USD): 2026-11-26: 1.0975 · 2026-11-25: 1.0935" in text
    assert "Per US dollar: 0.911162 euro on 2026-11-26" in text and "not a live" in text


def test_trial_rows_give_phase_sponsor_update_and_the_site_nearest_the_asked_point() -> None:
    url = (
        "https://clinicaltrials.gov/api/v2/studies?query.cond=type+1+diabetes"
        "&filter.overallStatus=RECRUITING&filter.geo=distance%2842.33855%2C-71.01825%2C50mi%29"
        "&aggFilters=ages%3Aadult&countTotal=true&pageSize=10"
    )
    study = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT06919354", "briefTitle": "GNTI-122 in T1D"},
            "statusModule": {
                "overallStatus": "RECRUITING",
                "lastUpdatePostDateStruct": {"date": "2026-10-20"},
            },
            "designModule": {"phases": ["PHASE1"]},
            "sponsorCollaboratorsModule": {"leadSponsor": {"name": "GentiBio, Inc"}},
            "contactsLocationsModule": {
                "locations": [
                    {"facility": "City of Hope", "city": "Duarte", "state": "California",
                     "status": "RECRUITING", "geoPoint": {"lat": 34.14, "lon": -117.98}},
                    {"facility": "Joslin Diabetes Center", "city": "Boston",
                     "state": "Massachusetts", "status": "RECRUITING",
                     "geoPoint": {"lat": 42.34, "lon": -71.11}},
                ]
            },
        }
    }  # fmt: skip
    text = record(url, {"studies": [study], "totalCount": 28})
    assert (
        "GNTI-122 in T1D · Phase 1 · GentiBio, Inc · RECRUITING · last update posted 2026-10-20"
        in text
    )
    assert "Nearest site: Joslin Diabetes Center, Boston, Massachusetts (RECRUITING), 5 mi" in text


def test_shortage_reports_read_newest_first_with_their_status_and_dates() -> None:
    url = (
        "https://api.fda.gov/drug/shortages.json?search=generic_name%3A%22amoxicillin%22"
        "&sort=update_date%3Adesc&limit=10"
    )
    row = {
        "status": "Current",
        "update_date": "11/20/2026",
        "initial_posting_date": "04/10/2020",
        "presentation": "Amoxicillin Oral Suspension, 250 mg/5 mL",
        "company_name": "Example Pharma",
        "availability": "Limited Availability",
        "shortage_reason": "Demand increase for the drug",
    }
    payload = {"meta": {"last_updated": "2026-11-26", "results": {"total": 3}}, "results": [row]}
    text = record(url, payload)
    assert "3 matching · data updated 2026-11-26" in text
    assert "Current · updated 2026-11-20 · Amoxicillin Oral Suspension, 250 mg/5 mL" in text
    assert "reason: Demand increase for the drug · first posted 2020-04-10" in text


@pytest.mark.parametrize("kind", ["shortages", "enforcement", "label"])
def test_an_openfda_search_that_matches_nothing_is_an_answer_not_a_broken_request(
    kind: str,
) -> None:
    url = f"https://api.fda.gov/drug/{kind}.json?search=generic_name%3A%22amoxicillin%22&limit=1"
    match = target(url)
    assert match is not None
    body = json.dumps({"error": {"code": "NOT_FOUND", "message": "No matches found!"}}).encode()
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    missing = RawResource(match.endpoint, match.endpoint, 404, {}, body, stamp)
    document = official.parse(url, (missing,), ScrapeOptions())
    assert document.ok and "openFDA has no " in document.markdown
    assert "matching this search" in document.markdown and "Check the search" in document.markdown
    # Any other 404 is still a failure, which leaves the address to the ordinary reader.
    other = RawResource(match.endpoint, match.endpoint, 404, {}, b'{"error": {"code": "X"}}', stamp)
    with pytest.raises(ValueError, match="incomplete record"):
        official.parse(url, (other,), ScrapeOptions())


def test_a_pubmed_search_lists_its_records_with_journal_and_date_in_its_order() -> None:
    url = (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed"
        "&term=semaglutide%5Bti%5D&retmode=json&sort=pub_date&retmax=2&tool=hearth"
    )
    match = target(url)
    assert match is not None and match.kind == "pubmed_search"
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    search = {"esearchresult": {"count": "14", "idlist": ["2", "1"], "querytranslation": "q"}}
    summary = {
        "result": {
            "uids": ["2", "1"],
            "2": {"pubdate": "2026 Apr 1", "fulljournalname": "JAMA internal medicine",
                  "title": "Newer trial.", "articleids": [{"idtype": "doi", "value": "10.1/x"}]},
            "1": {"pubdate": "2025 Nov", "source": "Eur J Heart Fail", "title": "Older trial."},
        }
    }  # fmt: skip
    first = RawResource(match.endpoint, match.endpoint, 200, {}, json.dumps(search).encode(), stamp)
    assert public_records.esummary(first.body) is not None
    second = RawResource("s", "s", 200, {}, json.dumps(summary).encode(), stamp)
    text = official.parse(url, (first, second), ScrapeOptions()).markdown
    assert "PubMed search · 14 matching" in text
    assert text.index("PMID 2") < text.index("PMID 1")
    assert "2026 Apr 1 · JAMA internal medicine · Newer trial. · DOI 10.1/x" in text


def test_two_currencies_per_euro_give_their_cross_rate_marked_as_computed() -> None:
    # The ECB answered JPY before USD for D.USD+JPY (2026-11-26): the record's order wins.
    url = (
        "https://data-api.ecb.europa.eu/service/data/EXR/D.USD+JPY.EUR.SP00.A"
        "?lastNObservations=1&format=jsondata"
    )
    payload = {
        "dataSets": [
            {"series": {"0:1:0:0:0": {"observations": {"0": [165.0]}},
                        "0:0:0:0:0": {"observations": {"0": [1.1]}}}}
        ],
        "structure": {
            "dimensions": {
                "series": [
                    {"id": "FREQ", "values": [{"id": "D"}]},
                    {"id": "CURRENCY", "values": [{"id": "USD", "name": "US dollar"},
                                                  {"id": "JPY", "name": "Japanese yen"}]},
                ],
                "observation": [{"id": "TIME_PERIOD", "values": [{"id": "2026-11-26"}]}],
            },
            "attributes": {"series": []},
        },
    }  # fmt: skip
    text = record(url, payload)
    assert "Japanese yen per euro (JPY): 2026-11-26: 165" in text
    assert "Per US dollar: 150 JPY on 2026-11-26 (165 / 1.1, computed here" in text


def test_a_repositorys_latest_release_reads_as_its_tag_date_and_notes() -> None:
    url = "https://api.github.com/repos/kubernetes-sigs/gateway-api/releases/latest"
    payload = {
        "tag_name": "v1.7.0",
        "name": "v1.7.0",
        "published_at": "2026-10-08T17:00:00Z",
        "html_url": "https://github.com/kubernetes-sigs/gateway-api/releases/tag/v1.7.0",
        "body": "## Highlights\nNew stable features.",
    }
    text = record(url, payload)
    assert (
        "GitHub latest release · kubernetes-sigs/gateway-api · v1.7.0 · published 2026-10-08"
        in text
    )
    assert target(url.replace("/latest", "")) is None


def raw_page(url: str, body: str) -> str:
    match = target(url)
    assert match is not None
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    resource = RawResource(match.endpoint, match.endpoint, 200, {}, body.encode(), stamp)
    return official.parse(url, (resource,), ScrapeOptions()).markdown


def test_the_feds_table_gives_the_current_range_and_when_it_last_changed() -> None:
    page = (
        "<html><body><p>Long prose about open market operations.</p><h4>2026</h4><table>"
        "<tr><th>Date</th><th>Increase</th><th>Decrease</th><th>Level (%)</th></tr>"
        "<tr><td>September 17</td><td>25</td><td>0</td><td>3.75-4.00</td></tr></table>"
        "<h4>2025</h4><table><tr><th>Date</th><th>Increase</th><th>Decrease</th>"
        "<th>Level (%)</th></tr><tr><td>December 11</td><td>0</td><td>25</td>"
        "<td>3.50-3.75</td></tr></table><p>Last Update: September 16, 2026</p></body></html>"
    )
    url = "https://www.federalreserve.gov/monetarypolicy/openmarket.htm"
    text = raw_page(url, page)
    assert "Federal funds target range: 3.75-4.00 percent · last changed September 17, 2026" in text
    assert "The table page's own stamp: Last Update September 16, 2026" in text
    # With the calendar read beside it: the latest meeting after the change that kept it.
    calendar = (
        "<html><body><h4>2026 FOMC Meetings</h4><div>September</div><div>16-17*</div>"
        "<div>October</div><div>27-28</div><h4>2099 FOMC Meetings</h4><div>January</div>"
        "<div>26-27</div></body></html>"
    )
    match = target(url)
    assert match is not None
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    first = RawResource(match.endpoint, match.endpoint, 200, {}, page.encode(), stamp)
    second = RawResource("c", "c", 200, {}, calendar.encode(), stamp)
    both = official.parse(url, (first, second), ScrapeOptions()).markdown
    assert "Kept at the latest FOMC meeting, October 27-28, 2026 (the Fed's FOMC calendar)" in both


def test_the_fomc_calendar_names_the_next_meeting_and_not_a_release_date() -> None:
    page = (
        "<html><body><h4>2026 FOMC Meetings</h4><div>October</div><div>27-28</div>"
        "<p>Minutes (Released November 18, 2026)</p><div>December</div><div>8-9*</div>"
        "<h4>2099 FOMC Meetings</h4><div>January</div><div>25</div><div>January</div>"
        "<div>26-27</div></body></html>"
    )
    text = raw_page("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", page)
    assert "Last meeting held:" in text and "November 18" not in text
    assert "January 26-27, 2099" in text and "January 25, 2099" not in text


def test_a_register_search_with_no_document_in_its_window_says_so() -> None:
    url = (
        "https://www.federalregister.gov/api/v1/documents.json?conditions%5Bagencies%5D%5B%5D="
        "homeland-security-department&conditions%5Bterm%5D=%22E-Verify%22"
        "&conditions%5Bpublication_date%5D%5Bgte%5D=2026-11-12"
        "&conditions%5Bpublication_date%5D%5Blte%5D=2026-11-26&order=newest&per_page=20"
    )
    text = record(url, {"count": 0, "results": []})
    assert "0 documents · published 2026-11-12 to 2026-11-26" in text
    assert "No document matched this search in this window." in text
    row = {
        "publication_date": "2026-11-17",
        "type": "Proposed Rule",
        "title": "Updating E-Verify record retention",
        "document_number": "2026-99990",
        "html_url": "https://www.federalregister.gov/d/2026-99990",
    }
    text = record(url, {"count": 1, "results": [row]})
    assert (
        "2026-11-17 · Proposed Rule · Updating E-Verify record retention · document 2026-99990"
        in text
    )


def test_a_repository_search_lists_owner_and_name_first() -> None:
    url = (
        "https://api.github.com/search/repositories?q=Kubernetes+Gateway+API+in%3Aname%2C"
        "description&sort=stars&order=desc&per_page=10"
    )
    item = {"full_name": "kubernetes-sigs/gateway-api", "description": "Next Ingress",
            "stargazers_count": 3058}  # fmt: skip
    text = record(url, {"total_count": 1, "items": [item]})
    assert "kubernetes-sigs/gateway-api · Next Ingress · 3058 stars" in text
