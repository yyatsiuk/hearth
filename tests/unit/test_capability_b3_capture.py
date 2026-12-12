"""The bench window is read by AppleScript, not by a debugger."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from evals.capability.capture_bench import (
    accepted,
    applescript,
    bracket,
    read_page,
    require_only_gold,
    window_check,
)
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
        if "shop.example" in script:
            return "not json"
        return '{"window":"ok"}'

    with pytest.raises(Reject, match="bench window did not answer"):
        read_page("https://shop.example/item", run)


def test_the_gold_check_needs_no_accessibility_permission() -> None:
    # 2026-12-11: reading Chrome's Profiles menu through System Events needed macOS
    # Accessibility for the whole agent process. Chrome itself now tells the profiles apart.
    for script in (applescript("https://shop.example/item"), window_check()):
        assert "System Events" not in script
        assert "about:blank" in script


def test_the_profile_is_proven_before_the_asked_page_opens() -> None:
    url = "https://shop.example/item"
    script = applescript(url)
    probe = script.index("execute theTab javascript \"'gold'\"")
    refused = script.index("wrong profile")
    opened = script.index(f'set URL of theTab to "{url}"')
    assert probe < refused < opened


def test_the_window_check_opens_no_page() -> None:
    script = window_check()
    assert "http" not in script
    assert "close theTab" in script


def _chrome(tmp_path: Path, allowed: dict[str, bool | None]) -> Path:
    cache = {f"Profile {n}": {"name": name} for n, name in enumerate(allowed)}
    (tmp_path / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    for folder, (_name, value) in zip(cache, allowed.items(), strict=True):
        (tmp_path / folder).mkdir()
        browser = {} if value is None else {"allow_javascript_apple_events": value}
        (tmp_path / folder / "Preferences").write_text(json.dumps({"browser": browser}))
    return tmp_path


def test_only_gold_allowing_apple_events_passes(tmp_path: Path) -> None:
    require_only_gold(_chrome(tmp_path, {"Own": None, "capbench": False, "capbench-gold": True}))


def test_another_profile_allowing_apple_events_stops_the_draw(tmp_path: Path) -> None:
    chrome = _chrome(tmp_path, {"Own": None, "capbench": True, "capbench-gold": True})
    with pytest.raises(PoolError, match="Profile 1") as caught:
        require_only_gold(chrome)
    assert "capbench" not in str(caught.value).replace("capbench-gold", "")


@pytest.mark.parametrize("gold", [False, None])
def test_gold_without_apple_events_stops_the_draw(tmp_path: Path, gold: bool | None) -> None:
    with pytest.raises(PoolError, match="off in capbench-gold"):
        require_only_gold(_chrome(tmp_path, {"capbench": False, "capbench-gold": gold}))


def test_no_gold_profile_stops_the_draw(tmp_path: Path) -> None:
    with pytest.raises(PoolError, match="no Chrome profile named capbench-gold"):
        require_only_gold(_chrome(tmp_path, {"capbench": False}))


def test_a_profile_without_preferences_counts_as_off(tmp_path: Path) -> None:
    chrome = _chrome(tmp_path, {"Own": True, "capbench-gold": True})
    (chrome / "Profile 0" / "Preferences").unlink()
    require_only_gold(chrome)
