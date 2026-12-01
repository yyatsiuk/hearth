"""Protocol outcome titles and posted values stay complete and attributed."""

import json
from typing import Any

from hearth.engine.adapters.official_data import trial
from hearth.engine.adapters.official_urls import Record

RECORD = Record("trial", "NCT00000001", "https://example.org/study")


def reading(protocol: list[str], results: list[dict[str, Any]] | None = None) -> str:
    body = {
        "protocolSection": {
            "identificationModule": {"nctId": RECORD.key, "briefTitle": "Example study"},
            "statusModule": {"lastUpdatePostDateStruct": {"date": "2026"}, "overallStatus": "DONE"},
            "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Example"}},
            "designModule": {"studyType": "INTERVENTIONAL"},
            "outcomesModule": {
                "primaryOutcomes": [{"measure": title, "timeFrame": "Week 3"} for title in protocol]
            },
        },
        "derivedSection": {"miscInfoModule": {"versionHolder": "2026"}},
        "hasResults": results is not None,
    }
    if results is not None:
        body["resultsSection"] = {"outcomeMeasuresModule": {"outcomeMeasures": results}}
    return "\n\n".join(trial(RECORD, json.dumps(body).encode()).fields)


def test_posted_results_bind_cells_and_analyses_to_their_own_group_ids() -> None:
    title = " ".join(["Long protocol outcome"] * 10) + " including its final event"
    result = {
        "type": "PRIMARY",
        "title": "Posted score",
        "timeFrame": "Week 5",
        "paramType": "MEAN",
        "unitOfMeasure": "points",
        "groups": [{"id": "g2", "title": "Comparison"}, {"id": "g1", "title": "Treatment"}],
        "classes": [
            {
                "title": "Morning",
                "categories": [
                    {
                        "title": "Seated",
                        "measurements": [
                            {"groupId": "g1", "value": "0"},
                            {"groupId": "g2", "value": "5.0"},
                        ],
                    }
                ],
            }
        ],
        "analyses": [
            {
                "groupIds": ["g2", "g1"],
                "paramType": "Mean difference",
                "paramValue": "5.0",
                "ciPctValue": "90",
                "ciNumSides": "ONE_SIDED",
                "ciLowerLimit": "1.0",
                "pValue": "<0.05",
            }
        ],
    }
    text = reading([title], [dict(result, type="SECONDARY", title="Other measure"), result])
    assert title + " · Week 3" in text
    assert "Posted score · Week 5" in text
    assert "Morning · Seated · Treatment: 0 points" in text
    assert "Morning · Seated · Comparison: 5.0 points" in text
    assert "Analysis (Comparison, Treatment): Mean difference 5.0" in text
    assert "90% one-sided CI lower limit 1.0" in text and "p-value <0.05" in text
    assert "Other measure" not in text


def test_oversize_outcomes_are_counted_and_never_partly_rendered() -> None:
    long = "Unfinished " * 520
    text = reading(
        [long, "Short endpoint"],
        [
            {
                "type": "PRIMARY",
                "title": "Portion of oversize measure",
                "analyses": [{"groupIds": [], "paramType": long, "paramValue": "1"}],
            },
            {"type": "PRIMARY", "title": "Later result", "reportingStatus": "NOT_REPORTED"},
        ],
    )
    assert len(text) <= 4950
    assert "Short endpoint" in text and "Later result" in text
    assert "Unfinished" not in text and "Portion of oversize measure" not in text
    assert "Protocol primary outcomes omitted: 1" in text
    assert "Posted primary outcomes omitted: 1" in text
    assert "not reported" in text.lower()


def test_no_posted_results_keeps_complete_protocol_outcomes() -> None:
    titles = [f"Endpoint {n}" for n in range(6)]
    text = reading(titles)
    assert "Study results posted: no" in text
    assert all(f"Primary outcome: {title} · Week 3" in text for title in titles)
    assert "Posted primary result" not in text and "omitted" not in text
