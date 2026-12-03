"""Synthetic model years with overlapping components, duplicate ODI IDs and mixed trims."""

import json
from datetime import UTC, datetime

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery
from hearth.offers.cars.problems.analysis import findings, matching_campaigns, year_row
from hearth.offers.cars.problems.models import Component
from hearth.offers.cars.problems.projection import project_complaints
from hearth.offers.cars.problems.sources import CAMPAIGNS, COMPLAINTS, OVERVIEW
from hearth.offers.cars.source_reads import wall_status

Q = CarQuery(kind="facts", make="Acme", model="Comet", years=(2020, 2020), topic="complaints")


def parse(provider, payload):
    (t,) = provider.targets(Q)
    doc = Document(
        url=t.url,
        final_url=t.url,
        status="ok",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        markdown=json.dumps(payload),
    )
    return provider.parse(Q, t, doc)


def fields(batch):
    return {c.field: c.value for r in batch.rows for c in r.claims}


def test_count_incidents_once_and_emit_only_allowlisted_examples():
    record = {
        "odiNumber": 123,
        "components": "FUEL SYSTEM, GASOLINE",
        "dateComplaintFiled": "01/01/2025",
        "crash": True,
        "fire": False,
        "numberOfInjuries": 2,
        "numberOfDeaths": 0,
        "summary": "The engine stalled. Please contact Private Person <private@example.com>.",
        "products": [{"productYear": "2020", "productMake": "Acme", "productModel": "Comet"}],
    }
    rows = [record, record | {"components": "ENGINE"}, record | {"odiNumber": 124, "fire": None}]
    reply = parse(COMPLAINTS, {"count": 3, "results": rows})
    values = fields(reply)
    assert values["unique_reports"] == 2 and values["crashes"] == 2 and values["injuries"] == 4
    assert "fires" not in values
    assert "FUEL SYSTEM, GASOLINE" in reply.model_dump_json()
    assert "stall" in reply.model_dump_json() and "Private Person" not in reply.model_dump_json()
    assert "private@example" not in reply.model_dump_json()
    assert not parse(COMPLAINTS, {"count": 4, "results": rows}).rows


def test_recall_urgency_union_and_distinct_campaigns():
    c = {
        "Make": "ACME",
        "Model": "Comet",
        "ModelYear": "2020",
        "Component": "POWER TRAIN:AXLE",
        "NHTSACampaignNumber": "24V001000",
        "parkIt": True,
        "parkOutSide": True,
    }
    b = parse(CAMPAIGNS, {"Count": 2, "results": [c, c]})
    assert fields(b)["campaigns"] == fields(b)["urgent"] == 1
    assert fields(b)["do_not_drive"] == fields(b)["park_outside"] == 1
    assert not parse(CAMPAIGNS, {"Count": 1, "results": [c | {"Model": "Comet EV"}]}).rows
    absent = c | {"parkIt": None, "parkOutSide": False}
    assert "urgent" not in fields(parse(CAMPAIGNS, {"Count": 1, "results": [absent]}))


def test_search_requires_all_results_and_exact_model_consensus_per_metric():
    car = {
        "modelYear": 2020,
        "make": "Acme",
        "vehicleModel": "Comet",
        "investigationsCount": 1,
        "manufacturerCommunicationsCount": 8,
    }
    rows = [
        car,
        car | {"vehicleModel": "Comet EV", "investigationsCount": 7},
        car | {"manufacturerCommunicationsCount": 10},
    ]
    page = {"status": 200, "pagination": {"offset": 0, "count": 3, "total": 3, "nextUrl": None}}
    b = parse(OVERVIEW, {"meta": page, "results": rows})
    assert fields(b)["investigations"] == 1 and "communications" not in fields(b)
    assert not parse(OVERVIEW, {"meta": page, "results": rows[:2]}).rows


def test_fuzzy_endpoint_records_are_scoped_before_counting():
    def record(odi, model, story):
        return {
            "odiNumber": odi,
            "components": "STEERING",
            "dateComplaintFiled": "01/01/2025",
            "summary": story,
            "products": [{"productYear": 2020, "productMake": "Acme", "productModel": model}],
        }

    scoped = [
        record(101, "COMET", "My vehicle lost power steering."),
        record(102, "Comet", "Shuddering was ruled out by the dealer."),
        record(103, "Comet", "The dealer told me some vehicles caught fire."),
        record(104, "COMET EV", "The car jerked."),
    ]
    b = parse(COMPLAINTS, {"count": 4, "results": scoped})
    assert fields(b)["unique_reports"] == fields(b)["total_records"] == 3
    assert b.coverage[0].source_total == 4
    assert [c.value for r in b.rows for c in r.claims if c.field == "example"] == [
        "reported a loss of steering assist"
    ]
    assert not parse(COMPLAINTS, {"count": 1, "results": [scoped[0] | {"products": []}]}).rows


def test_use_a_trim_query_only_for_one_verified_official_product():
    cars = [
        {
            "modelYear": 2020,
            "make": "Acme",
            "vehicleModel": "Comet SE",
            "artemisId": 123,
            "investigationsCount": 0,
            "manufacturerCommunicationsCount": 9,
        },
        {
            "modelYear": 2020,
            "make": "Acme",
            "vehicleModel": "Comet SEL",
            "artemisId": 123,
            "investigationsCount": 0,
            "manufacturerCommunicationsCount": 9,
        },
    ]
    page = {"status": 200, "pagination": {"count": 2, "offset": 0, "total": 2, "nextUrl": None}}

    def run(items):
        return fields(parse(OVERVIEW, {"meta": page, "results": items}))

    assert run(cars)["lookup_model"] == "Comet SE"
    assert not run([cars[0], cars[1] | {"artemisId": 124}])
    assert not run([cars[0], cars[1] | {"vehicleModel": "Comet ELECTRIC"}])


def test_disputed_zero_is_visible_and_cannot_win_the_ranking():

    o = {
        "modelYear": 2020,
        "make": "Acme",
        "vehicleModel": "Comet",
        "complaintsCount": 8,
        "recallsCount": 2,
        "investigationsCount": 1,
    }
    p = {"status": 200, "pagination": {"count": 1, "total": 1, "offset": 0, "nextUrl": None}}
    result = year_row(
        2020,
        (
            parse(CAMPAIGNS, {"Count": 0, "results": []}),
            parse(OVERVIEW, {"meta": p, "results": [o]}),
            parse(COMPLAINTS, {"count": 0, "results": []}),
        ),
    )
    assert (result.complaints, result.overview_complaints, result.complaint_conflict) == (
        0,
        8,
        True,
    )
    assert (result.recalls, result.overview_recalls, result.urgent) == (0, 2, None)
    assert findings((result,)) == (None, (), ())


def test_exact_subcomponent_matches_campaign():

    c = {
        "Make": "Acme",
        "Model": "Comet",
        "ModelYear": "2020",
        "Component": "POWER TRAIN:CLUTCH",
        "NHTSACampaignNumber": "24V001000",
        "parkIt": False,
        "parkOutSide": False,
    }
    r = year_row(2020, (parse(CAMPAIGNS, {"Count": 1, "results": [c]}),))
    match = Component(name="POWER TRAIN:CLUTCH", count=3, examples=())
    assert matching_campaigns(r, match) == ("24V001000",)
    assert matching_campaigns(r, match.model_copy(update={"name": "POWER TRAIN:AXLE"})) == ()


def test_refusal_in_json_envelope_is_never_projected_as_zero():
    (t,) = COMPLAINTS.targets(Q)
    d = Document(
        url=t.url,
        final_url=t.url,
        http_status=200,
        status="ok",
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
        markdown=json.dumps({"count": 0, "results": [], "Message": "Access denied"}),
    )
    assert wall_status(project_complaints(d)) == "refused"
