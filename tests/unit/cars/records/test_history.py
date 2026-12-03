from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.models import Document
from hearth.offers.cars.contracts import CarQuery, ReadTarget
from hearth.offers.cars.history import PROVIDERS

Q = CarQuery(kind="history", topic="reports")
READ = datetime(2026, 11, 26, tzinfo=UTC)
SOURCES = {p.key: p for p in PROVIDERS}


def menu(key, markdown, **extra):
    p = SOURCES[key]
    (t,) = p.targets(Q)
    doc = Document(
        url=t.url, final_url=t.url, fetched_at=READ, markdown=markdown, status="ok", **extra
    )
    return p.parse(Q, t, doc)


def test_report_packages_ignore_per_report_savings_and_checkout():
    text = """## 1 Select Your Package
1 CARFAX Report
$51.95
($51.95/Report)
SAVE $31
2 CARFAX Reports
$72.95
($36.48/Report)
## 2 Payment Method
4 CARFAX Reports
$1.00
"""
    reply = menu("carfax", text)
    assert [(r.claims[0].value, r.claims[1].value) for r in reply.rows] == [
        (1, Decimal("51.95")),
        (2, Decimal("72.95")),
    ]
    assert all(c.refs[0].read_at == READ for r in reply.rows for c in r.claims)
    assert not any(c.field == "days" for r in reply.rows for c in r.claims)


def test_autocheck_duration_is_scoped_to_its_package():
    reply = menu(
        "autocheck",
        """##### Single Report
Access vehicle data updates for 8 days
$ 28.19
##### 5 Reports for 18 Days
No recurring charge.
$ 60.13
## Other products
$ 9.99""",
    )
    fields = [{c.field: c.value for c in r.claims} for r in reply.rows]
    assert fields == [
        {"report_count": 1, "report_price_usd": Decimal("28.19"), "days": 8},
        {"report_count": 5, "report_price_usd": Decimal("60.13"), "days": 18},
    ]


def test_directory_lists_publisher_and_never_reports_a_title_or_follows_a_link():
    reply = menu(
        "nmvtis",
        """## Approved NMVTIS Data Providers
## Approved NMVTIS Data Provider's Links for both Commercial & Public Customers - [Public](#public)
## Approved NMVTIS Data Provider's Links for Commercial Customers Only - [Commercial](#commercial)
[Go to ExampleReports.com](https://example.com/)
## Approved NMVTIS Data Providers for Commercial Customers Only
[Go to CommercialOnly.com](https://example.com/commercial)
## Other resources
[Go to Outside.com](https://outside.com/)""",
    )
    assert [c.value for r in reply.rows for c in r.claims] == ["ExampleReports.com"]
    assert not reply.followups


@pytest.mark.parametrize(
    "key,url",
    [
        ("carfax", "https://secure.carfax.com/creditCard.cfx?previousPage=vhrl&vin=1"),
        ("autocheck", "https://www.autocheck.com/members/login.do"),
        ("nmvtis", "https://vehiclehistory.bja.ojp.gov/nmvtis_vehiclehistory?plate=1"),
    ],
)
def test_menu_routes_stop_at_exact_public_get(key, url):
    assert not SOURCES[key].matches(url)
    assert not menu(key, "No usable response.").rows
    blocked = menu(key, "# Verification failed\nTry again.")
    assert not blocked.rows and blocked.coverage[0].status == "refused"


def test_public_carfax_landing_example_cannot_be_used_as_pricing_or_history():
    p = SOURCES["carfax"]
    t = ReadTarget(
        source="carfax", url="https://www.carfax.com/vehicle-history-reports/", role="terms"
    )
    doc = Document(
        url=t.url,
        final_url=t.url,
        status="ok",
        markdown="Sample Vehicle\n1 CARFAX Report\n$12.00",
        fetched_at=READ,
    )
    assert not p.parse(Q, t, doc).rows
