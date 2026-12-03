from datetime import UTC, datetime
from decimal import Decimal

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.official import PROVIDERS, economy_catalog

EPA = next(p for p in PROVIDERS if p.key == "epa")
READ = datetime(2026, 11, 26, tzinfo=UTC)
MENU = (
    "https://www.fueleconomy.gov/ws/rest/vehicle/menu/options?year=2019&make=Honda&model=CR-V+AWD"
)
DETAIL = "https://www.fueleconomy.gov/ws/rest/vehicle/31873"


def parse(q, url, text):
    t = ReadTarget(source="epa", url=url, role="record")
    return EPA.parse(
        q, t, Document(url=url, final_url=url, markdown=text, status="ok", fetched_at=READ)
    )


def test_configuration_menu_keeps_both_engines_and_does_not_guess():
    q = CarQuery(
        kind="facts", topic="economy", make="Honda", model="CR-V", years=(2019, 2019), urls=(MENU,)
    )
    text = """<menuItems>
    <menuItem><text>Auto (AV-S7), 4 cyl, 2.4 L</text><value>40857</value></menuItem>
    <menuItem><text>Auto (AV-S7), 4 cyl, 1.5 L Turbo</text><value>40858</value></menuItem>
    </menuItems>"""
    reply = parse(q, MENU, text)
    assert [{c.field: c.value for c in r.claims}["epa_id"] for r in reply.rows] == [
        "40857",
        "40858",
    ]
    assert not reply.followups and not any(c.unit == "MPG_US" for r in reply.rows for c in r.claims)
    assert not parse(q.model_copy(update={"model": "Pilot"}), MENU, text).rows


def test_gasoline_and_alternate_ratings_stay_bound_to_fuel_and_id():
    q = CarQuery(
        kind="facts",
        topic="economy",
        urls=(DETAIL,),
        make="Ford",
        model="E150 Van FFV",
        years=(2012, 2012),
    )
    text = """<vehicle><id>31873</id><year>2012</year><make>Ford</make><model>E150 Van FFV</model>
    <displ>4.6</displ><trany>Automatic 4-spd</trany><fuelType1>Regular Gasoline</fuelType1>
    <fuelType2>E85</fuelType2><city08>13</city08><highway08>17</highway08><comb08>15</comb08>
    <cityA08>8</cityA08><highwayA08>12</highwayA08><combA08>10</combA08></vehicle>"""
    reply = parse(q, DETAIL, text)
    fields = {c.field: c for c in reply.rows[0].claims}
    assert fields["engine_l"].value == Decimal("4.6")
    assert [fields[k].value for k in ("city_mpg", "highway_mpg", "combined_mpg")] == [13, 17, 15]
    assert "Gasoline" in fields["city_mpg"].qualifier
    for change in (
        text.replace("31873", "31872"),
        text.replace("2012", "2021"),
        "<vehicle/>",
        text[:-2],
    ):
        assert not parse(q, DETAIL, change).rows


def test_detail_cannot_answer_for_the_other_engine():
    q = CarQuery(kind="facts", topic="economy", urls=(DETAIL,), trim="2.4 L")
    text = (
        "<vehicle><id>31873</id><year>2012</year><make>Ford</make><model>Van</model>"
        "<displ>4.6</displ><fuelType1>Regular Gasoline</fuelType1>"
        "<city08>13</city08><highway08>17</highway08><comb08>15</comb08></vehicle>"
    )
    assert not parse(q, DETAIL, text).rows
    assert parse(q.model_copy(update={"trim": "4.6 L"}), DETAIL, text).rows


def test_single_menu_choice_rechecks_its_vehicle_even_for_a_url_only_query():
    q = CarQuery(kind="facts", topic="economy", urls=(MENU,))
    single = (
        "<menuItems><menuItem><text>Auto, 4 cyl, 2.4 L</text>"
        "<value>40857</value></menuItem></menuItems>"
    )
    (selected,) = parse(q, MENU, single).followups
    detail = (
        "<vehicle><id>40857</id><year>2019</year><make>Honda</make><model>CR-V AWD</model>"
        "<displ>2.4</displ><cylinders>4</cylinders><drive>All-Wheel Drive</drive>"
        "<fuelType1>Regular Gasoline</fuelType1><city08>21</city08><highway08>27</highway08>"
        "<comb08>24</comb08></vehicle>"
    )
    doc = Document(
        url=selected.url, final_url=selected.url, status="ok", markdown=detail, fetched_at=READ
    )
    verified = EPA.parse(q, selected, doc)
    assert [r.url for r in verified.rows[0].refs] == [selected.url, MENU]
    for a, b in [("Honda", "Ford"), ("2019", "2020"), ("2.4", "1.5"), ("CR-V AWD", "Civic AWD")]:
        assert not EPA.parse(
            q, selected, doc.model_copy(update={"markdown": detail.replace(a, b)})
        ).rows


def test_vin_and_numbered_record_must_agree_on_engine_and_drive():
    vin = "000TEST023X000341"
    url = f"https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValues/{vin}?format=json"
    q = CarQuery(kind="facts", topic="economy", vin=vin, urls=(url, DETAIL))
    vpic = next(p for p in PROVIDERS if p.key == "vpic")
    (vt,) = vpic.targets(q)
    raw = (
        '{"Count":1,"Results":[{"VIN":"000TEST023X000341","ErrorCode":"0","Make":"Demo",'
        '"Model":"Example","ModelYear":"2019","DriveType":"AWD/All-Wheel Drive",'
        '"DisplacementL":"1.998","EngineCylinders":"4"}]}'
    )
    (detail,) = vpic.parse(
        q, vt, Document(url=url, final_url=url, status="ok", fetched_at=READ, markdown=raw)
    ).followups
    xml = (
        "<vehicle><id>31873</id><year>2019</year><make>Demo</make><model>Example</model>"
        "<displ>2.0</displ><cylinders>4</cylinders><drive>All-Wheel Drive</drive>"
        "<fuelType1>Regular Gasoline</fuelType1><city08>20</city08><highway08>25</highway08>"
        "<comb08>22</comb08></vehicle>"
    )
    doc = Document(url=DETAIL, final_url=DETAIL, status="ok", fetched_at=READ, markdown=xml)
    assert {r.url for r in EPA.parse(q, detail, doc).rows[0].refs} == {url, DETAIL}
    for a, b in [("2.0", "2.4"), ("All-Wheel Drive", "Front-Wheel Drive")]:
        assert not EPA.parse(q, detail, doc.model_copy(update={"markdown": xml.replace(a, b)})).rows


def test_electric_ratings_stay_in_miles_per_gallon_equivalent():
    q = CarQuery(kind="facts", topic="economy", urls=(DETAIL,))
    t = EPA.targets(q)[0]
    body = (
        "<vehicle><id>31873</id><year>2018</year><make>Demo</make><model>Example</model>"
        "<fuelType1>Electricity</fuelType1><city08>91</city08><highway08>85</highway08>"
        "<comb08>88</comb08></vehicle>"
    )
    doc = Document(url=t.url, final_url=t.url, status="ok", markdown=body, fetched_at=READ)
    fields = {c.field: c for c in EPA.parse(q, t, doc).rows[0].claims}
    assert fields["combined_mpge"].value == 88 and fields["combined_mpge"].qualifier == "MPGe"
    assert "combined_mpg" not in fields


def test_epa_menu_matches_all_configs_with_the_requested_trim() -> None:
    rows = (
        {
            "model": "Example",
            "baseModel": "Example",
            "year": "2021",
            "make": "Demo",
            "id": "1",
            "displ": "3.5",
            "cylinders": "6",
        },
        {
            "model": "Example SE/LE",
            "baseModel": "Example",
            "year": "2021",
            "make": "Demo",
            "id": "2",
            "displ": "2.5",
            "cylinders": "4",
            "drive": "Front-Wheel Drive",
        },
        {
            "model": "Example AWD SE/LE",
            "baseModel": "Example",
            "year": "2021",
            "make": "Demo",
            "id": "3",
            "displ": "2.5",
            "cylinders": "4",
            "drive": "All-Wheel Drive",
        },
    )
    q = CarQuery(
        kind="facts", topic="economy", make="Demo", model="Example", years=(2021, 2021), trim="SE"
    )
    assert [r["id"] for r in economy_catalog.catalog_matches(q, rows)] == ["2", "3"]
