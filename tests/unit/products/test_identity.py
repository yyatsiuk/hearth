"""Identity on synthetic titles: the asked product, its variants, bundles and accessories."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from hearth.offers.cars.contracts import Ref
from hearth.offers.products.contracts import Listing
from hearth.offers.products.identity import classify
from hearth.offers.products.query import ProductQuery
from hearth.offers.products.variants import condition, missing_feature, variant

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


@pytest.mark.parametrize(
    ("model", "title", "verdict"),
    [
        ("Luma Console 2", "Luma Console 2 Silicone Thumb Grip Caps", "accessory"),
        ("Luma Console 2", "Luma Console 2 Camera", "accessory"),
        ("Luma Console 2 Camera", "Luma Console 2 Camera", "match"),
        ("Luma View 2", "Luma View 2 Camera", "match"),
    ],
)
def test_console_peripherals_have_their_own_price(model: str, title: str, verdict: str) -> None:
    assert classify(ProductQuery(model=model), _listing(title))[0] == verdict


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
        ("Sony WH-1000XM6 Headphones (Brand New)", "new"),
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


IPHONE = ProductQuery(model="iPhone 17", features=("256GB",))
IPHONE_PRO = ProductQuery(model="iPhone 17 Pro")
POT = ProductQuery(model="Instant Pot Duo 6 quart")
DELL = ProductQuery(model="Dell S2725QC 27 inch 4K monitor")
LG = ProductQuery(model="LG C5 65 inch OLED evo TV OLED65C5PUA")


@pytest.mark.parametrize(
    ("q", "title", "verdict"),
    [
        # Titles read live on 2026-11-26.
        (IPHONE, "Apple iPhone 17 256GB - Black", "match"),
        (IPHONE, "Refurbished Apple iPhone 17 Pro Max A3257 256GB, Cosmic Orange", "other"),
        (IPHONE, "Apple - iPhone 17 Pro 1TB - Cosmic Orange (Verizon)", "other"),
        (IPHONE, "OtterBox Apple iPhone 18 Pro Max and iPhone 17 Pro Max Commuter Case", "other"),
        (IPHONE_PRO, "Apple iPhone 17 Pro Max 256GB Deep Blue", "other"),
        (IPHONE_PRO, "Apple iPhone 17 Pro 256GB Deep Blue", "match"),
        (POT, "Instant Pot Duo 6 Qt 7-In-1 Electric Pressure Cooker, Stainless Steel", "match"),
        (POT, "Instant Pot 6Qt DUO 7-In-1 Multi-Cooker, Pressure Cook, Slow Cook", "match"),
        (POT, "Instant Pot Duo 7-In-1 Electric Pressure Cooker, 6 Quart Stainless Steel", "match"),
        (POT, "Instant Pot Duo 6 Quart 7-In-1 Cooker Stainless. Instant Pot. Silver.", "match"),
        (POT, "Instant Pot Duo Plus 6-quart Multi-Use Pressure Cooker", "other"),
        (POT, "Instant Pot Duo Crisp 6-Quart 11-in-1 Air Fryer and Pressure Cooker", "other"),
        (POT, "Instant Pot Duo Nova 6 Qt Electric Pressure Cooker 1000W", "other"),
        (POT, "Replacement Parts Kit for Instant Pot Duo 5, 6 Quart (5/6QT)", "accessory"),
        (DELL, 'Dell - S2725QC 27" IPS LED 4K UHD 120Hz 8ms FreeSync Premium Monitor', "match"),
        (DELL, "Dell 27 Plus 4K USB-C Monitor - S2725QC 27-Inch 120Hz", "match"),
        (DELL, "Dell S 27 4K Monitor - S2725QS", "other"),
        (DELL, 'Dell 27" 4K (3840 X 2160) Monitor, 120Hz, AMD Freesync Premium', "unconfirmed"),
        (LG, 'LG - 65" Class C5 Series OLED evo 4K UHD Smart webOS TV (2025)', "match"),
        (DYSON, "Genuine Dyson Laser Slim Fluffy Optic Cleanerhead V15 Detect Vacuum", "accessory"),
    ],
)
def test_identity_on_live_titles(q: ProductQuery, title: str, verdict: str) -> None:
    assert classify(q, _listing(title))[0] == verdict


def test_a_carrier_locked_phone_is_a_variant_the_query_did_not_ask_for() -> None:
    locked = _listing("Verizon iPhone 17 256Gb Black")
    assert dict(variant(IPHONE, locked)).get("carrier") == "verizon"
    assert "carrier" not in dict(variant(IPHONE, _listing("Apple iPhone 17 256GB Unlocked")))


SWITCH = ProductQuery(model="Nintendo Switch 2")
APPLE_17 = ProductQuery(model="Apple iPhone 17")
A7 = ProductQuery(model="Sony a7 IV")


@pytest.mark.parametrize(
    ("q", "title", "verdict"),
    [
        # Titles read live on 2026-11-26. The product's own titles name it at the head.
        (SWITCH, "Nintendo Switch 2 Console", "match"),
        (SWITCH, "Nintendo Switch 2 System", "match"),
        (SWITCH, "Restored Nintendo Switch 2 System - Console Only - BEESKB6AA", "match"),
        (
            SWITCH,
            "Nintendo™ Switch 2 The Legend of Zelda 40th Anniversary Edition Console System",
            "match",
        ),
        (SWITCH, "Switch 2 System", "match"),  # Best Buy leaves the brand out.
        (SWITCH, "Nintendo Switch™ 2 System", "match"),
        (APPLE_17, "Restored Premium Apple iPhone 17 - Fully Unlocked - 256 GB Black", "match"),
        (APPLE_17, "iPhone 17 512GB Sage", "match"),
        (IPHONE, "Apple - iPhone 17 256GB - Black (AT&T)", "match"),
        (A7, "Sony a7 IV Mirrorless Camera", "match"),
        (
            A7,
            "Sony A7 IV Ilce-7M4 - Digital Camera - Mirrorless - 33.0 MP - Full Frame - 4K / 60 Fps"
            " - Body Only - Bluetooth, Wi-Fi",
            "match",
        ),
        (A7, "Sony A7 IV Mirrorless Camera ILCE-7M4/B", "match"),
        # Another product names itself first: a game, an accessory, a lens kit.
        (SWITCH, "Donkey Kong Bananza - Nintendo Switch 2", "other"),
        (SWITCH, "Minecraft - Nintendo Switch 2", "other"),
        (SWITCH, "Nintendo Switch Sports Resort - Nintendo Switch 2 (Digital)", "other"),
        (SWITCH, "The Legend of Zelda: Breath of the Wild - Nintendo Switch 2 Edition", "other"),
        (SWITCH, "Nintendo™ The Legend of Zelda: Ocarina of Time - Nintendo Switch 2", "other"),
        (SWITCH, "tomtoc FancyCase-G05 Slim Case for Nintendo Switch 2 (Black)", "accessory"),
        (
            SWITCH,
            "Switch 2 Grip Case, Dockable Protective Cover with Screen Protector",
            "accessory",
        ),
        (APPLE_17, "iPhone 17 Silicone Case with MagSafe", "accessory"),
        (APPLE_17, "Apple iPhone 17 Clear Case with MagSafe", "accessory"),
        (A7, "SmallRig HawkLock Quick Release Cage for Sony a7 V, a7R V & a7 IV", "accessory"),
        (A7, "AOI UH-A7IV Underwater Housing for Sony a7 IV", "accessory"),
        (A7, "Sony a7 IV Mirrorless Camera with 28-70mm f/3.5-5.6 II Lens", "bundle"),
    ],
)
def test_the_product_is_named_at_the_head_of_its_own_title(
    q: ProductQuery, title: str, verdict: str
) -> None:
    assert classify(q, _listing(title))[0] == verdict
