"""The words sent to each store's search: the model plus the asked features that narrow it."""

import pytest

from hearth.offers.products.query import ProductQuery
from hearth.offers.products.wording import wordings


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        (
            ProductQuery(model="Apple iPhone 17", features=("256GB", "unlocked")),
            ("Apple iPhone 17 256GB unlocked", "Apple iPhone 17"),
        ),
        (
            ProductQuery(model="Sony WH-1000XM6", features=("black",)),
            ("Sony WH-1000XM6 black", "Sony WH-1000XM6"),
        ),
        (
            ProductQuery(model="iPad Air 11 M3", features=("128GB", "Wi-Fi")),
            ("iPad Air 11 M3 128GB Wi-Fi", "iPad Air 11 M3"),
        ),
        (
            ProductQuery(model="Instant Pot Duo", features=("6 quart",)),
            ("Instant Pot Duo 6 quart", "Instant Pot Duo"),
        ),
        # A feature the model words already hold is not typed twice.
        (
            ProductQuery(model="Samsung S90F 65 inch OLED QN65S90F", features=("65",)),
            ("Samsung S90F 65 inch OLED QN65S90F", None),
        ),
        (
            ProductQuery(model="Nintendo Switch 2", features=("Switch",)),
            ("Nintendo Switch 2", None),
        ),
        # A feature that does not narrow a search is added only for the second wording.
        (
            ProductQuery(model="Dyson V15 Detect", features=("Absolute",)),
            ("Dyson V15 Detect", "Dyson V15 Detect Absolute"),
        ),
    ],
)
def test_the_first_search_carries_the_features_that_narrow_it(
    q: ProductQuery, expected: tuple[str, str | None]
) -> None:
    assert wordings(q) == expected
