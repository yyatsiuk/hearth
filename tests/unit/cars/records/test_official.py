import json
from datetime import UTC, datetime

import pytest

from hearth.engine.adapters import official_data, official_output, official_urls
from hearth.engine.direct.client import RawResource
from hearth.models import Document, ScrapeOptions
from hearth.offers.cars.analysis import analyze
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.official import PROVIDERS
from hearth.offers.cars.official.common import batch, claim, ref, row
from hearth.offers.cars.official.investigations import ARCHIVE_URL
from hearth.offers.cars.official.nhtsa import NHTSA
from hearth.offers.cars.official.reconcile import reconcile_investigations
from hearth.offers.cars.render import render

READ = datetime(2026, 11, 26, tzinfo=UTC)
VIN = "000TEST023X000341"
YMM = {"make": "Honda", "model": "CR-V", "years": (2019, 2019)}
SOURCES = {p.key: p for p in PROVIDERS}


def parse(key, query, url, payload, **details):
    target = ReadTarget(source=key, url=url, role="record")
    doc = Document(
        url=url, final_url=url, status="ok", markdown=payload, fetched_at=READ, **details
    )
    return SOURCES[key].parse(query, target, doc)


def test_vpic_requires_echo_clean_decode_and_real_configuration():
    q = CarQuery(kind="facts", vin=VIN)
    (target,) = SOURCES["vpic"].targets(q)
    sample = {
        "VIN": VIN,
        "ErrorCode": "0",
        "ModelYear": "2003",
        "Make": "HONDA",
        "Model": "Accord",
        "Trim": "EX-V6",
        "BodyClass": "Coupe",
        "EngineCylinders": "6",
        "Doors": "2",
        "PlantCity": "MARYSVILLE",
    }

    def decode(record):
        return parse("vpic", q, target.url, json.dumps({"Count": 1, "Results": [record]}))

    good = decode(sample)
    fields = {c.field: c.value for c in good.rows[0].claims}
    assert (
        fields["year"],
        fields["body"],
        fields["plant_city"],
        fields["cylinders"],
        fields["doors"],
    ) == (2003, "Coupe", "MARYSVILLE", 6, 2)
    for change in ({"VIN": "000TEST033X000350"}, {"ErrorCode": "0,14"}, {"Model": ""}):
        assert not decode(sample | change).rows
    assert "trim" not in {
        c.field for c in decode(sample | {"Trim": "Not Applicable"}).rows[0].claims
    }


def test_model_year_campaigns_from_real_adapter_output():
    q = CarQuery(kind="facts", topic="recalls", **YMM)
    (t,) = SOURCES["nhtsa"].targets(q)
    record = official_urls.vehicle_record("2019", "honda", "cr-v")
    campaign = {
        "ModelYear": "2019",
        "Make": "Honda",
        "Model": "CR-V",
        "Component": "SEAT BELTS:BUCKLE",
        "NHTSACampaignNumber": "23V158000",
        "ReportReceivedDate": "07/03/2023",
        "Summary": "The latch can stick.",
        "Consequence": "The belt may remain open.",
        "Remedy": "Replace the latch. Manufacturer support: 202-555-0142.",
    }
    body = json.dumps({"Count": 1, "results": [campaign]}).encode()
    raw = RawResource(
        url=t.url, final_url=t.url, status=200, headers={}, body=body, fetched_at=READ
    )
    doc = official_output.render(
        t.url, record, raw, official_data.vehicle(record, body), ScrapeOptions()
    )
    batch = SOURCES["nhtsa"].parse(q, t, doc)
    fields = {c.field: c.value for c in batch.rows[0].claims}
    assert fields["campaign_id"] == "23V158000"
    assert fields["remedy"] == "Replace the latch. Manufacturer support: [contact omitted]."
    assert "vin_repair_status" not in fields
    assert "VIN" in batch.coverage[0].reason


def test_complaints_count_once_per_exact_group_and_never_echo_narrative():
    q = CarQuery(kind="facts", topic="complaints", limit=1, **YMM)
    (t,) = SOURCES["nhtsa"].targets(q)

    def complaint(odi, component, filed):
        return {
            "odiNumber": odi,
            "components": component,
            "dateComplaintFiled": filed,
            "dateOfIncident": "01/01/2025",
            "summary": "SYNTHETIC PRIVATE TEXT",
            "products": [
                {
                    "type": "Vehicle",
                    "productYear": "2019",
                    "productMake": "HONDA",
                    "productModel": "CR-V",
                }
            ],
        }

    latest = complaint(12340002, "STEERING", "10/22/2026")
    rows = [
        complaint(12340001, "STEERING", "10/21/2026"),
        latest,
        latest,
        complaint(12340003, "FUEL SYSTEM, GASOLINE", "10/23/2026"),
    ]

    def run(data):
        return parse("nhtsa", q, t.url, json.dumps(data))

    batch = run({"count": 4, "results": rows})
    groups = [{c.field: c.value for c in r.claims} for r in batch.rows]
    assert groups[0]["unique_reports"] == 3 and groups[0]["total_records"] == 4
    assert (groups[0]["component"], groups[0]["component_count"], groups[0]["odi_id"]) == (
        "STEERING",
        2,
        "12340002",
    )
    assert groups[0]["filed_date"] == "2026-10-22"
    assert groups[1]["component"] == "FUEL SYSTEM, GASOLINE"
    assert "SYNTHETIC PRIVATE" not in batch.model_dump_json()
    for broken in ({"count": 9, "results": rows}, {"count": 4, "results": [*rows[:-1], {}]}):
        bad = run(broken)
        assert not bad.rows and bad.coverage[0].status == "partial"
    truncated = parse("nhtsa", q, t.url, json.dumps({"count": 4, "results": rows})[:-2])
    assert not truncated.rows and truncated.coverage[0].status == "partial"


@pytest.mark.parametrize(
    "key,url",
    [
        (
            "vpic",
            f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{VIN}?format=json&vin=extra",
        ),
        ("nhtsa", "https://api.nhtsa.gov/complaints/complaintsByVehicle?model=CR-V&modelYear=2019"),
        ("epa", "https://www.fueleconomy.gov/ws/rest/vehicle/12?model=other"),
        ("iihs", "https://www.iihs.org/ratings/vehicle/example/../../2019"),
    ],
)
def test_only_exact_public_record_forms(key, url):
    assert not SOURCES[key].matches(url)


def test_configuration_binds_tests_and_counts_to_the_exact_vehicle():
    url = "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V/SUV/AWD"
    q = CarQuery(kind="facts", topic="safety", urls=(url,), **YMM)
    text = """# 2019 Honda CR-V SUV AWD
**Investigations**3
5/5 Overall Safety Rating
Side Crash
2/5
Rollover
[Image: four stars]4/5
Rollover Resistance Star Rating"""
    fields = {c.field: c.value for c in parse("nhtsa", q, url, text).rows[0].claims}
    assert (fields["overall_stars"], fields["rollover_stars"], fields["scale_max"]) == (5, 4, 5)
    assert not parse("nhtsa", q, url, text.replace("SUV AWD", "SUV FWD")).rows
    case = q.model_copy(update={"topic": "investigations"})
    fields = {c.field: c.value for c in parse("nhtsa", case, url, text).rows[0].claims}
    assert fields["investigations_count"] == 3 and "action_id" not in fields


def test_iihs_keeps_driver_side_grade_and_award_conditions():
    url = "https://www.iihs.org/ratings/vehicle/honda/cr-v-4-door-suv/2019"
    q = CarQuery(kind="facts", topic="safety", urls=(url,), **YMM)
    text = (
        "# 2019 Honda CR-V\nAward applies only to vehicles with "
        "[optional front crash prevention](link) and [specific headlights](link)\n"
        "## Crashworthiness\n| [Small overlap front: passenger-side](link) | M |\n"
        "| [Small overlap front: driver-side](link) | G |"
    )
    claims = parse("iihs", q, url, text).rows[0].claims
    assert [c.value for c in claims if c.field == "driver_small_overlap"] == ["G"]
    assert [c.value for c in claims if c.field == "award_conditions"] == [
        "optional front crash prevention",
        "specific headlights",
    ]
    for heading in ("2018 Honda CR-V", "2019 Honda CR-V Hybrid"):
        assert not parse("iihs", q, url, text.replace("2019 Honda CR-V", heading)).rows


def test_clean_vin_decode_yields_scoped_model_recall_followup_only_after_validation():
    q = CarQuery(kind="facts", vin=VIN, topic="recalls")
    (t,) = SOURCES["vpic"].targets(q)
    assert not SOURCES["nhtsa"].targets(q)
    record = {"ErrorCode": "0", "VIN": VIN, "ModelYear": "2003", "Make": "HONDA", "Model": "Accord"}
    reply = parse("vpic", q, t.url, json.dumps({"Count": 1, "Results": [record]}))
    assert [u.url for u in reply.followups] == [
        "https://api.nhtsa.gov/recalls/recallsByVehicle?make=honda&model=accord&modelYear=2003"
    ]


def test_reconciliation_keeps_model_count_and_dated_actions_on_separate_sources():

    url = "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V/SUV/AWD"
    q = CarQuery(kind="facts", topic="investigations", **YMM)
    page = parse("nhtsa", q, url, "# 2019 Honda CR-V SUV AWD\n**Investigations**3")
    t = ReadTarget(source="nhtsa", url=ARCHIVE_URL, role="record")
    doc = Document(url=t.url, final_url=t.url, status="ok", fetched_at=READ)
    r = ref(t, doc, "distinct action IDs matching year, make and model")

    def archive(model):
        return batch(
            t,
            doc,
            [
                row(
                    r,
                    "case-total",
                    (
                        claim(r, "verified_actions_count", 2, "count"),
                        claim(r, "year", 2019),
                        claim(r, "make", "HONDA"),
                        claim(r, "model", model),
                    ),
                )
            ],
        )

    compared = reconcile_investigations((page, archive("CR-V")))[0]
    note = next(c for c in compared.rows[0].claims if c.field == "investigation_count_agreement")
    assert note.value == "counts differ" and [r.url for r in note.refs] == [url, ARCHIVE_URL]
    assert reconcile_investigations((page, archive("Civic")))[0] == page


def test_vin_and_configuration_url_cannot_describe_different_vehicles():
    url = "https://www.nhtsa.gov/vehicle/2019/HONDA/CR-V/SUV/AWD"
    q = CarQuery(kind="facts", topic="safety", vin=VIN, urls=(url,))
    text = "# 2019 Honda CR-V SUV AWD\nOverall Safety Rating\n5/5"
    assert not parse("nhtsa", q, url, text).rows
    assert not parse("nhtsa", q.model_copy(update={"vin": None, "trim": "FWD"}), url, text).rows


def test_vin_scoped_followup_preserves_decode_provenance():
    q = CarQuery(kind="facts", vin=VIN, topic="complaints")
    (t,) = SOURCES["vpic"].targets(q)
    record = {"ErrorCode": "0", "VIN": VIN, "ModelYear": "2003", "Make": "HONDA", "Model": "Accord"}
    decoded = parse("vpic", q, t.url, json.dumps({"Count": 1, "Results": [record]}))
    (next_read,) = decoded.followups
    doc = Document(
        url=next_read.url,
        final_url=next_read.url,
        status="ok",
        markdown='{"count":0,"results":[]}',
        fetched_at=READ,
    )
    zero = SOURCES["nhtsa"].parse(q, next_read, doc)
    assert {r.url for r in zero.rows[0].refs} == {t.url, next_read.url}


def test_model_overview_binds_stars_to_displayed_test_configuration():
    q = CarQuery(kind="history", make="Honda", model="Accord", years=(2005, 2005))
    url = "https://www.nhtsa.gov/vehicle/2005/HONDA/ACCORD"
    body = "# 2005 HONDA ACCORD4 DR \\| FWD\n4/5 Overall Safety Rating\n**Investigations**0"
    records = parse("nhtsa", q, url, body)
    fields = {c.field: c.value for r in records.rows for c in r.claims}
    assert fields["overall_stars"] == 4 and fields["investigations_count"] == 0
    assert fields["body"] == "4 DR" and fields["drivetrain"] == "FWD"
    assert not parse("nhtsa", q, url, body.replace("ACCORD4", "ACCORD HYBRID4")).rows


def test_model_count_rejects_an_unrelated_heading_even_if_title_matches():
    q = CarQuery(kind="history", make="Demo", model="Example", years=(2010, 2010))
    url = "https://www.nhtsa.gov/vehicle/2010/DEMO/EXAMPLE"
    result = parse(
        "nhtsa",
        q,
        url,
        "# 2011 OTHER VEHICLE\nInvestigations: 12",
        title="2010 Demo Example | NHTSA",
    )
    assert not result.rows


def test_decode_accepts_year_inside_inclusive_range():
    q = CarQuery(kind="facts", topic="decode", vin=VIN, years=(2018, 2020))
    (target,) = SOURCES["vpic"].targets(q)
    for year in (2019, 2018, 2020, 2017, 2021):
        vehicle = {
            "VIN": VIN,
            "ErrorCode": "0",
            "ModelYear": str(year),
            "Make": "Example",
            "Model": "Demo",
        }
        result = parse("vpic", q, target.url, json.dumps({"Count": 1, "Results": [vehicle]}))
        assert bool(result.rows) == (2018 <= year <= 2020)


def test_model_year_reply_renders_every_recall_with_date_flag_and_summary() -> None:
    q = CarQuery(kind="facts", topic="recalls", make="Demo", model="Comet", years=(2020, 2020))
    (target,) = NHTSA.targets(q)
    cards = "\n\n".join(
        f"## 20V{i:06d} · ELECTRICAL SYSTEM:TRACTION BATTERY\n"
        "Received (DD/MM/YYYY): 20/02/2020 · Park Outside: yes\n"
        "Demo is recalling certain 2020 Comets. The battery may overheat while charging."
        for i in range(1, 9)
    )
    doc = Document(
        url=target.url,
        final_url=target.url,
        status="ok",
        fetched_at=datetime(2026, 11, 26, tzinfo=UTC),
        markdown="# 2020 Demo Comet recalls\nNHTSA lists 8 model-year campaigns.\n" + cards,
    )
    reply = render(analyze(q, (NHTSA.parse(q, target, doc),)), q)
    assert "20V000008" in reply and "2020-02-20" in reply
    assert "Park outside" in reply and "The battery may overheat while charging." in reply
    assert "Traction battery" in reply


def test_vin_recalls_list_every_campaign_and_counts_that_agree() -> None:
    # 2026-11-26: a VIN check showed "Showing 5 of 7 verified records" against "6 campaigns".
    q = CarQuery(kind="facts", vin=VIN, topic="recalls")
    (t,) = SOURCES["vpic"].targets(q)
    record = {"ErrorCode": "0", "VIN": VIN, "ModelYear": "2003", "Make": "HONDA", "Model": "Accord"}
    decoded = parse("vpic", q, t.url, json.dumps({"Count": 1, "Results": [record]}))
    (follow,) = decoded.followups
    cards = "\n\n".join(
        f"## 03V{i:06d} · AIR BAGS:FRONTAL\nReceived (DD/MM/YYYY): {i:02d}/02/2020\n"
        "Honda is recalling certain 2003 Accords. The inflator may rupture."
        for i in range(1, 7)
    )
    listed = "# 2003 honda accord recalls\nNHTSA lists {} model-year campaigns.\n"
    for total in (6, 7):
        text = listed.format(total) + cards
        doc = Document(
            url=follow.url, final_url=follow.url, status="ok", markdown=text, fetched_at=READ
        )
        recalls = SOURCES["nhtsa"].parse(q, follow, doc)
        reply = render(analyze(q, (decoded, recalls)), q)
        assert all(f"03V{i:06d}" in reply for i in range(1, 7))
        assert "Showing" not in reply and "The inflator may rupture." in reply
        count = reply.splitlines()[1]
        first = "6 model-year campaigns" if total == 6 else "6 of the 7 model-year campaigns"
        assert count.startswith(first)
        assert t.url in reply


def test_complaints_leave_out_reports_that_name_only_another_model():
    # NHTSA's "focus" endpoint also returns FOCUS ELECTRIC reports (33 of 3,805 for 2012).
    q = CarQuery(kind="facts", topic="complaints", make="Ford", model="Focus", years=(2012, 2012))
    (t,) = SOURCES["nhtsa"].targets(q)

    def complaint(odi, model):
        product = {"type": "Vehicle", "productYear": "2012", "productMake": "FORD"}
        return {
            "odiNumber": odi,
            "components": "POWER TRAIN",
            "dateComplaintFiled": "10/21/2026",
            "products": [{**product, "productModel": model}],
        }

    rows = [complaint(1001, "FOCUS"), complaint(1002, "FOCUS"), complaint(1003, "FOCUS ELECTRIC")]
    batch = parse("nhtsa", q, t.url, json.dumps({"count": 3, "results": rows}))
    fields = {c.field: c.value for c in batch.rows[0].claims}
    assert (fields["unique_reports"], fields["component_count"]) == (2, 2)
    assert batch.coverage[0].status == "ok"
    assert "1 report names another model (FOCUS ELECTRIC)" in batch.coverage[0].reason
    assert batch.coverage[0].source_total == 3
