"""Which openFDA, NWS, USGS and ECB records answer a question; real phrasings and misses."""

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from hearth.answers.records.fda import labels, recalls
from hearth.answers.records.fresh import quakes, rates, weather

TODAY = date(2026, 11, 26)


def controls(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


@pytest.mark.parametrize(
    ("question", "term"),
    [
        ("FDA label for apixaban: does it warn about NSAIDs", 'openfda.generic_name:"apixaban"'),
        ("What does the boxed warning for warfarin say?", 'openfda.generic_name:"warfarin"'),
        ("metformin prescribing information maximum daily dose", 'generic_name:"metformin"'),
        # A brand is searched as a brand, beside its generic when one is named.
        ("Does the Eliquis package insert list drug interactions with aspirin?",
         'openfda.brand_name:"eliquis"'),
        ("FDA label Eliquis apixaban warning NSAIDs ibuprofen", 'openfda.brand_name:"eliquis"'),
        ("drug label of lisinopril contraindications", 'openfda.generic_name:"lisinopril"'),
        ("Show the medication guide for sertraline", 'openfda.generic_name:"sertraline"'),
    ],
)  # fmt: skip
def test_a_label_question_names_the_makers_current_label(question: str, term: str) -> None:
    (record,) = labels(question, TODAY)
    asked = controls(record.url)
    assert record.url.startswith("https://api.fda.gov/drug/label.json?")
    assert term in asked["search"]
    assert asked["search"].endswith("AND openfda.is_original_packager:true")
    assert asked["sort"] == "effective_time:desc" and asked["limit"] == "1"


@pytest.mark.parametrize(
    "question",
    [
        "As of November 23, 2026, which issue number topped vercel/next.js's open issues with "
        "the exact bug label when ranked by number of comments, excluding pull requests?",
        "What does the FDA say about apixaban?",
        "How do I label a drug storage shelf?",
        "What is the boxed warning?",
        "FDA recalls of metformin in the last 90 days",
        "Which grocery labels list added sugar per FDA rules?",
    ],
)
def test_other_questions_name_no_label(question: str) -> None:
    assert labels(question, TODAY) == ()


@pytest.mark.parametrize(
    ("question", "search", "start"),
    [
        ("FDA recalls of metformin in the last 90 days", "metformin", "20260828"),
        ("drug recalls in the past 30 days", "", "20261027"),
        ("Has the FDA announced any valsartan recalls in the last 6 months?", "valsartan",
         "20260530"),
        ("FDA drug recalls in the past week", "", "20261119"),
    ],
)  # fmt: skip
def test_a_drug_recall_question_names_the_reports_in_its_window(
    question: str, search: str, start: str
) -> None:
    (record,) = recalls(question, TODAY)
    asked = controls(record.url)
    assert asked["search"].startswith(f"report_date:[{start} TO 20261126]")
    assert (f'product_description:"{search}"' in asked["search"]) == bool(search)


@pytest.mark.parametrize(
    "question",
    [
        "What hazard prompted the CPSC recall of Acme Trailhead camp stoves?",
        "What NHTSA campaign number identifies the recall covering the 2019 Honda CR-V for "
        "front seat belt buckle release buttons?",
        "How do FDA drug recalls work?",
        "FDA food recalls in the last 30 days",
    ],
)
def test_other_questions_name_no_recall_reports(question: str) -> None:
    assert recalls(question, TODAY) == ()


@pytest.mark.parametrize(
    ("question", "point", "days"),
    [
        ("weather forecast for Truckee, CA on Saturday", "39.3505,-120.1939", "Saturday"),
        ("What's the forecast for Boston, MA this weekend?", "42.3385,-71.0182",
         "Saturday, Sunday"),
        ("Denver, Colorado weather tomorrow", "39.7619,-104.8811", "Friday"),
        ("forecast tonight for Seattle, WA", "47.6193,-122.3515", "Tonight"),
        ("NWS forecast for 47.6, -122.3 on Friday", "47.6,-122.3", "Friday"),
        ("What daytime high in °F does the latest NWS point forecast give for the next "
         "Saturday at South Lake Tahoe (38.94, \u2212119.99)?", "38.94,-119.99", "Saturday"),
    ],
)  # fmt: skip
def test_a_forecast_question_names_the_point_forecast(question: str, point: str, days: str) -> None:
    (record,) = weather(question, TODAY)
    assert record.url == f"https://api.weather.gov/points/{point}"
    assert record.title.startswith("NWS's own point forecast · ") and record.title.endswith(days)


@pytest.mark.parametrize(
    "question",
    [
        "Microsoft revenue forecast for next quarter in Redmond, WA",
        "weather in Paris, France this weekend",
        "forecast for Truckee, CA",
        "Who won the weather-forecasting prize on Saturday?",
        "What is the weather like on Mars today?",
        "GDP forecast for California today",
    ],
)
def test_other_questions_name_no_forecast(question: str) -> None:
    assert weather(question, TODAY) == ()


@pytest.mark.parametrize(
    ("question", "asked"),
    [
        ("earthquakes of magnitude 4 or larger in California in the last 7 days",
         {"minmagnitude": "4", "starttime": "2026-11-19", "minlatitude": "32.27"}),
        ("M4.5+ quakes near Anchorage, AK this week",
         {"minmagnitude": "4.5", "maxradiuskm": "100", "starttime": "2026-11-19"}),
        ("Any earthquakes above magnitude 3 within 50 km of Ridgecrest, CA in the past 24 hours?",
         {"minmagnitude": "3", "maxradiuskm": "50", "starttime": "2026-11-25"}),
        ("earthquakes in Alaska in the past month",
         {"minmagnitude": "2.5", "starttime": "2026-10-27"}),
        ("recent earthquakes in Oklahoma", {"starttime": "2026-11-19"}),
        ("earthquakes larger than 5 near Seattle, WA in the last 30 days",
         {"minmagnitude": "5", "latitude": "47.61933"}),
    ],
)  # fmt: skip
def test_an_earthquake_question_names_the_usgs_query(question: str, asked: dict[str, str]) -> None:
    (record,) = quakes(question, TODAY)
    assert record.url.startswith("https://earthquake.usgs.gov/fdsnws/event/1/query?")
    assert asked.items() <= controls(record.url).items()


@pytest.mark.parametrize(
    "question",
    [
        "What causes earthquakes?",
        "earthquakes in Japan in the last 7 days",
        "Earthquake insurance cost in California",
        "Which magnitude scale does USGS use for quakes?",
        "How did the 1906 San Francisco earthquake start?",
        "earthquake drill schedule for schools in Oregon",
    ],
)
def test_other_questions_name_no_earthquake_list(question: str) -> None:
    assert quakes(question, TODAY) == ()


@pytest.mark.parametrize(
    ("question", "series"),
    [
        ("USD to EUR exchange rate today", "D.USD.EUR"),
        ("What is the ECB's latest euro reference exchange rate in US dollars per euro?",
         "D.USD.EUR"),
        ("EUR/JPY rate", "D.JPY.EUR"),
        ("exchange rate between the British pound and the euro", "D.GBP.EUR"),
        ("convert 100 Swiss francs to euros", "D.CHF.EUR"),
        ("USD to JPY exchange rate", "D.USD+JPY.EUR"),
    ],
)  # fmt: skip
def test_a_rate_question_names_the_ecb_reference_rate(question: str, series: str) -> None:
    (record,) = rates(question, TODAY)
    assert record.url.startswith(f"https://data-api.ecb.europa.eu/service/data/EXR/{series}.")
    assert "not a quote" in record.title


@pytest.mark.parametrize(
    "question",
    [
        "What is Mexico's latest World Bank GDP per capita in current US dollars, rounded to "
        "the nearest dollar?",
        "What is the New York Fed's latest effective federal funds rate?",
        "What January 2027 round-trip economy starting fare in USD does Japan Airlines "
        "currently display from San Francisco to Tokyo?",
        "What is the exchange rate?",
        "exchange rate of bitcoin to dollars",
        "How much is the 30-year fixed mortgage rate in dollars?",
    ],
)
def test_other_questions_name_no_reference_rate(question: str) -> None:
    assert rates(question, TODAY) == ()
