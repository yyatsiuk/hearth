"""Identity on synthetic titles: the asked product, its variants, bundles and accessories."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.cars.contracts import Ref
from hearth.products.contracts import Listing
from hearth.products.identity import classify, condition, missing_feature, variant
from hearth.products.query import ProductQuery

AT = datetime(2026, 11, 26, tzinfo=UTC)
PAGE = "https://shop.example.com/search?q=x"


def _listing(title: str, **extra: object) -> Listing:
    ref = Ref(source="shop", url=PAGE, read_at=AT, locator="card 1")
    fields: dict[str, object] = {
        "source": "shop",
        "store": "Shop",
        "title": title,
        "price": Decimal("348.00"),
        "url": "https://shop.example.com/p/1",
        "ref": ref,
    }
    return Listing.model_validate({**fields, **extra})


SONY = ProductQuery(model="Sony WH-1000XM6")
PODS = ProductQuery(model="AirPods Pro 3", make="Apple")
IPAD = ProductQuery(model="iPad Air 11 M3", features=("128GB", "Wi-Fi"))
DYSON = ProductQuery(model="Dyson V15 Detect")


@pytest.mark.parametrize(
    ("q", "title", "verdict"),
    [
        (SONY, "Sony - WH-1000XM6- Best Wireless Noise Cancelling Headphones - Black", "match"),
        (SONY, "Sony WH1000XM6/B Headphone (BT)", "match"),
        (SONY, "Sony WH-1000XM6-BLACK Wireless Noise Cancelling Headphones", "match"),
        (SONY, "Sony WH-1000XM5 Wireless Noise Cancelling Headphones - Black", "other"),
        (SONY, "Sony WF-1000XM6 Truly Wireless Earbuds - Silver", "other"),
        (SONY, "Sony Carrying Case for WH-1000XM6 Noise-Canceling Headphones (Black)", "accessory"),
        (SONY, "Dekoni Audio Earpads for Sony WH1000XM6 Headphones (Pair)", "accessory"),
        (SONY, "Sony WH-1000XM6 Replacement Ear Pads", "accessory"),
        (SONY, "Bundle - Sony - WH-1000XM6 Headphones (Black) with Air Tracker Tag", "bundle"),
        (SONY, "Sony WH-1000XM6 Headphones, Black + Charging Kit (International Model)", "bundle"),
        (SONY, "Sony WH-1000XM6 Headphones with a 2 Year Amber Protection Plan", "bundle"),
        (SONY, "Sony WH-1000XM6 Wireless Headphones with Kanto Living Headphone Stand", "bundle"),
        (SONY, "Sony WH-1000XM6 Headphones with QN3 Processor (Silver)", "match"),
        (SONY, "Sony WH-1000XM6 Wireless Noise …", "unconfirmed"),
        (PODS, "Apple AirPods Pro 3 Wireless Earbuds, Active Noise Cancellation", "match"),
        (PODS, "Apple AirPods Pro (3rd generation) with MagSafe Charging Case (USB-C)", "match"),
        (PODS, "Apple AirPods Pro 2 Wireless Earbuds, USB-C Charging, 3.5mm adapter", "other"),
        (PODS, "Apple AirPods Pro 3 Charging Case", "accessory"),
        (PODS, "Apple Airpods Pro 3 White Bluetooth In-Ear Earbuds W/ Magsafe Case ANC", "match"),
        (PODS, "Silicone Case Cover Compatible with Apple AirPods Pro 3", "accessory"),
        (PODS, "Apple AirPods Pro 3 Charging Case Only Replacement", "accessory"),
        (IPAD, 'Apple 11" iPad Air (M3, Wi-Fi Only, 128GB, Blue)', "match"),
        (IPAD, "Apple iPad Air 13-inch (M3) Wi-Fi 128GB - Purple", "other"),
        (IPAD, "Magic Keyboard for iPad Air 11-inch (M3) - White", "accessory"),
        (IPAD, "OtterBox iPad Air 11-inch (M3), iPad Air 11-inch (M2) Defender Case", "accessory"),
        (IPAD, 'ZAGG iPad Air 10.9"/iPad Air 11" (M3/M2) Glass Screen Protector', "accessory"),
        (IPAD, 'Apple iPad Air 11" (7th Gen, M3) (WiFi + LTE) - Unlocked - 128GB', "match"),
        (DYSON, "Dyson V15 Detect Absolute Cordless Vacuum | Yellow/Nickel", "match"),
        (DYSON, "Dyson V15 Detect Battery", "accessory"),
        (DYSON, "Dyson V15s Detect Submarine Cordless Vacuum", "other"),
    ],
)
def test_classify(q: ProductQuery, title: str, verdict: str) -> None:
    assert classify(q, _listing(title))[0] == verdict


def test_stated_model_number_overrides_a_title_match() -> None:
    other = _listing("Sony WH-1000XM6 style headphones", ids=(("mpn", "WH-CH720N/B"),))
    same = _listing("Sony WH-1000XM6 headphones", ids=(("mpn", "WH1000XM6/B"),))
    assert classify(SONY, other)[0] == "other"
    assert classify(SONY, same)[0] == "match"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Restored Sony WH-1000XM6 Headphones - Midnight Blue", "refurbished"),
        ("(Open Box) Sony WH-1000XM6 Headphones, Black", "open box"),
        ("Pre-Owned Sony WH-1000XM6 Headphones", "used"),
        ("Sony WH-1000XM6 Headphones (Brand New)", None),
    ],
)
def test_condition_from_title(title: str, expected: str | None) -> None:
    assert condition(_listing(title)) == expected


def test_variants_and_features() -> None:
    absolute = _listing("Dyson V15 Detect Absolute Cordless Vacuum | Yellow/Nickel")
    assert dict(variant(DYSON, absolute)) == {"version": "absolute", "colour": "yellow/nickel"}
    ipad = _listing("Apple iPad Air 11-inch (M3) Wi-Fi 128GB - Blue")
    cellular = _listing("Apple iPad Air 11-inch (M3) Wi-Fi + Cellular 128GB - Blue")
    assert missing_feature(IPAD, ipad, variant(IPAD, ipad)) is None
    assert missing_feature(IPAD, cellular, variant(IPAD, cellular)) == "Wi-Fi"
    black = ProductQuery(model="Sony WH-1000XM6", features=("black",))
    unstated = _listing("Sony WH-1000XM6 Wireless Noise-Canceling Headphones")
    silver = _listing("Sony WH-1000XM6 Headphones (Platinum Silver)")
    assert missing_feature(black, unstated, variant(black, unstated)) == "black"
    assert missing_feature(black, silver, variant(black, silver)) == "black"
    stated = _listing("Sony WH-1000XM6 Headphones", colour="Black")
    assert missing_feature(black, stated, variant(black, stated)) is None
