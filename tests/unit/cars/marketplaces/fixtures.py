"""Shared synthetic document factory for marketplace tests."""

from datetime import UTC, datetime

from hearth.models import Document
from hearth.offers.cars.contracts import Batch, CarQuery, ReadTarget, Row
from hearth.offers.cars.registry import providers

AUTO = "https://www.autotrader.com/cars-for-sale/vehicle/800000101"
AUTO_INDEX = (
    "https://www.autotrader.com/cars-for-sale/toyota/camry/seattle-wa?searchRadius=50&zip=98101"
)
TRUE = "https://www.truecar.com/used-cars-for-sale/listings/toyota/camry/location-seattle-wa/"
VIN = "4T1B11HK6KUZZ0001"
LIST_VIN = "4T1DAACK6SUZZ0001"
AUTOLIST = "https://www.autolist.com/toyota-camry-seattle-wa"
HEMMINGS = "https://www.hemmings.com/classifieds/cars-for-sale"
GURUS = "https://www.cargurus.com/Cars/l-Used-Toyota-Camry-Seattle-d292_L37788"
STAMP = datetime(2026, 11, 26, 1, tzinfo=UTC)
Q = CarQuery(
    kind="listings",
    make="Toyota",
    model="Camry",
    years=(2019, 2022),
    price_usd=(10000, 25000),
    miles=(25000, 80000),
    zip="98101",
    radius_mi=50,
)


def parse(key: str, url: str, markdown: str, *, q: CarQuery = Q, **extra: object) -> Batch:
    provider = next(p for p in providers() if p.key == key)
    assert provider.matches(url)
    target = ReadTarget(source=key, url=url, role="subject")
    doc = Document.model_validate(
        {"url": url, "final_url": url, "markdown": markdown, "fetched_at": STAMP, "status": "ok"}
        | extra
    )
    return provider.parse(q, target, doc)


def values(row: Row, field: str) -> list[object]:
    return [claim.value for claim in row.claims if claim.field == field]
