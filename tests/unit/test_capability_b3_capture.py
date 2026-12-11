"""The bench window is read by AppleScript, not by a debugger."""

from __future__ import annotations

import pytest
from evals.capability.capture_bench import accepted, applescript, bracket, read_page
from evals.capability.network import PoolError, Reject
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


def test_a_wrong_tab_is_rejected_after_one_retry() -> None:
    calls = {"n": 0}

    def run(_script: str) -> str:
        calls["n"] += 1
        return '{"error":"wrong tab"}'

    with pytest.raises(Reject, match="wrong tab"):
        read_page("https://shop.example/item", run)
    assert calls["n"] == 2


def test_the_script_checks_the_gold_profile_and_opens_the_tab() -> None:
    script = applescript("https://shop.example/item")
    assert "capbench-gold" in script
    assert "make new tab" in script
    assert "close theTab" in script
    assert "ld+json" in script
    assert "itemprop" in script


def test_the_same_price_is_not_volatile() -> None:
    marked = bracket(_view("40.00"), _view("40.00"))
    assert not marked.volatile


@pytest.mark.parametrize(
    "reply",
    ['{"error":"no window"}', '{"error":"wrong profile"}', "not json"],
)
def test_a_missing_gold_window_stops_the_draw_instead_of_rejecting(reply: str) -> None:
    # Pilot 2026-12-10: with no capbench-gold window, all 200 W1 attempts were logged as
    # rejected candidates. A resumed draw replays those rejections, so the row could never fill.
    with pytest.raises(PoolError, match="capbench-gold"):
        read_page("https://shop.example/item", lambda _script: reply)


def test_a_page_that_hangs_a_live_window_is_rejected_not_stopped() -> None:
    # The window answers the check script, so the failed read belongs to this page.
    def run(script: str) -> str:
        if "make new tab" in script:
            return "not json"
        return '{"window":"ok"}'

    with pytest.raises(Reject, match="bench window did not answer"):
        read_page("https://shop.example/item", run)
