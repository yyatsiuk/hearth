"""Publisher record views on small synthetic payloads: authors, trials near a place."""

from urllib.parse import parse_qs, urlsplit

from hearth.engine.adapters.official_urls import target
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
    assert "Per US dollar: 0.9112 euro on 2026-11-26" in text and "not a live" in text
