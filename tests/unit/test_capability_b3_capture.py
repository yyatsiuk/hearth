"""The bench window is read by AppleScript, not by a debugger."""

from __future__ import annotations

import pytest
from evals.capability.capture_bench import accepted, applescript, bracket, read_page
from evals.capability.shops_b3 import PageView, SpecRow


def _view(price: str) -> PageView:
    return PageView(
        url="https://shop.example/item",
        title="Wool coat",
        specs=(SpecRow("Material", "wool"),),
        price=price,
        currency="USD",
        text="Material wool",
    )


def test_the_script_reads_the_front_window_and_does_not_attach_a_debugger() -> None:
    script = applescript("https://shop.example/item")
    assert "execute" in script and "javascript" in script
    assert "shop.example/item" in script
    assert "remote-debugging" not in script
    assert "playwright" not in script.casefold()


def test_a_window_reading_becomes_the_capture_interface() -> None:
    payload = (
        '{"url":"https://shop.example/item","title":"Wool coat","text":"Material wool",'
        '"specs":[{"label":"Material","value":"wool"}],"price":"40.00","currency":"USD",'
        '"needsZip":false,"needsLogin":false,"multiVariant":false,"priceRange":false}'
    )
    view = read_page("https://shop.example/item", lambda _script: payload)
    assert view.specs == (SpecRow("Material", "wool"),)
    assert view.price == "40.00"
    assert view.currency == "USD"


def test_a_changed_price_is_volatile_and_either_value_stands() -> None:
    marked = bracket(_view("40.00"), _view("42.00"))
    assert marked.volatile
    assert accepted(marked) == frozenset({"40.00 USD", "42.00 USD"})


def test_the_same_price_is_not_volatile() -> None:
    marked = bracket(_view("40.00"), _view("40.00"))
    assert not marked.volatile
    with pytest.raises(ValueError, match="wrong tab"):
        read_page("https://shop.example/item", lambda _script: '{"error":"wrong tab"}')
