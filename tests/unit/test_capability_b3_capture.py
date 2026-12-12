"""Gold capture through JavaScript for Automation, with no live browser."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import playwright
import pytest
from evals.capability.capture_bench import (
    _FOUND,
    _LAST_READ,
    GOLD_PACE_S,
    accepted,
    bracket,
    find_gold,
    gold_window,
    osascript,
    pace,
    read_page,
    read_script,
    require_only_gold,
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


@pytest.fixture(autouse=True)
def _forget_gold_window() -> Iterator[None]:
    _FOUND.clear()
    yield
    _FOUND.clear()


@pytest.mark.parametrize(
    ("pids", "expected"),
    [("41\n", []), ("41\n42\n43\n", ["42"]), ("42\n44\n", [])],
)
def test_runner_uses_jxa_and_only_passes_a_unique_main_pid(pids: str, expected: list[str]) -> None:
    flags = {41: ["--user-data-dir=/other"], 42: [], 43: ["--user-data-dir", "/tmp"], 44: []}

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if command == ["/usr/bin/pgrep", "-x", "Google Chrome"]:
            return subprocess.CompletedProcess(command, 0, pids)
        assert command == ["osascript", "-l", "JavaScript", "-", *expected]
        assert kwargs["input"] == find_gold()
        return subprocess.CompletedProcess(command, 0, '{"window":7}\n')

    with patch("subprocess.run", run), patch("psutil.Process") as process:
        process.side_effect = lambda pid: Mock(**{"cmdline.return_value": ["Chrome", *flags[pid]]})
        assert gold_window(osascript) == 7


def test_generated_scripts_run_in_stub_windows_by_name_and_pid() -> None:
    url = 'https://shop.example/a"b?x=\\test&y=雪'
    scripts = {"find": find_gold(), "read": read_script(url, 7), "url": url}
    # The Playwright wheel includes Node on machines without a separate install.
    node = shutil.which("node") or Path(playwright.__file__).parent / "driver/node"
    stub = Path(__file__).parents[1] / "support/gold_chrome.mjs"
    subprocess.run([node, stub], input=json.dumps(scripts), text=True, check=True)


def _chrome_with(read_reply: str, gold: str = '{"window":7}') -> Callable[[str], str]:
    """A stand-in for osascript: answers the window search with gold, every read with read_reply."""

    def run(script: str) -> str:
        return gold if script == find_gold() else read_reply

    return run


def test_the_script_reads_the_gold_window_and_does_not_attach_a_debugger() -> None:
    script = read_script("https://shop.example/item", 7)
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
    view = read_page("https://shop.example/item", _chrome_with(payload))
    assert view.specs == (SpecRow("Material", "wool"),)
    assert view.price == "40.00"
    assert view.currency == "USD"


def test_a_changed_price_is_volatile_and_either_value_stands() -> None:
    marked = bracket(_view("40.00"), _view("42.00"))
    assert marked.volatile
    assert accepted(marked) == frozenset({"40.00 USD", "42.00 USD"})


def test_a_wrong_tab_is_rejected_after_one_retry() -> None:
    calls = {"n": 0}

    def run(script: str) -> str:
        if script == find_gold():
            return '{"window":7}'
        calls["n"] += 1
        return '{"error":"wrong tab"}'

    with pytest.raises(Reject, match="wrong tab"):
        read_page("https://shop.example/item", run)
    assert calls["n"] == 2


def test_the_script_checks_the_gold_profile_and_opens_the_tab() -> None:
    script = read_script("https://shop.example/item", 7)
    assert "location.href" in script
    assert "location.replace('about:blank')" in script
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
        read_page("https://shop.example/item", _chrome_with(reply, '{"error":"no window"}'))


def test_a_window_that_stops_answering_as_gold_stops_the_draw() -> None:
    searches = iter(['{"window":7}', '{"error":"no window"}'])

    def run(script: str) -> str:
        if script == find_gold():
            return next(searches)
        return '{"error":"wrong profile"}'

    with pytest.raises(PoolError, match="capbench-gold"):
        read_page("https://shop.example/item", run)


def test_a_page_that_hangs_a_live_window_is_rejected_not_stopped() -> None:
    # The window answers the check script, so the failed read belongs to this page.
    run = _chrome_with("not json")

    with pytest.raises(Reject, match="bench window did not answer"):
        read_page("https://shop.example/item", run)


def test_the_gold_check_needs_no_accessibility_permission() -> None:
    # 2026-12-11: reading Chrome's Profiles menu through System Events needed macOS
    # Accessibility for the whole agent process. Chrome itself now tells the profiles apart.
    for script in (read_script("https://shop.example/item", 7), find_gold()):
        assert "System Events" not in script
        assert "tell application" not in script


def test_the_capture_never_brings_chrome_forward() -> None:
    # Measured 2026-12-11: AppleScript "make new tab" and "set URL" made Chrome the frontmost
    # app over the owner's work; "execute ... javascript" and property reads did not.
    for script in (read_script("https://shop.example/item", 7), find_gold()):
        assert ".tabs.push" not in script
        assert ".url =" not in script
        assert "activate" not in script
        assert "windows[0]" not in script


def test_the_window_search_opens_no_page() -> None:
    script = find_gold()
    assert "http" not in script and "location" not in script


def test_the_gold_window_is_found_once_and_again_after_it_closes() -> None:
    searches = iter(['{"window":7}', '{"window":9}'])
    reads: list[str] = []
    payload = '{"url":"https://shop.example/item","title":"Wool coat","text":"Material wool"}'

    def run(script: str) -> str:
        if script == find_gold():
            return next(searches)
        reads.append(script)
        return '{"error":"no window"}' if len(reads) == 1 else payload

    url = "https://shop.example/item"
    read_page(url, run)
    read_page(url, run)
    assert reads == [read_script(url, 7), read_script(url, 9), read_script(url, 9)]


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


def test_a_hidden_gold_window_stops_the_draw_without_a_rejection() -> None:
    # 2026-12-11: hidden, the gold tab got Home Depot's error page; on screen, the real page.
    reads = {"n": 0}

    def run(script: str) -> str:
        if script == find_gold():
            return '{"window":7}'
        reads["n"] += 1
        return '{"error":"gold window hidden"}'

    with pytest.raises(PoolError, match="hidden"):
        read_page("https://shop.example/item", run)
    assert reads["n"] == 1


def test_gold_reads_of_one_shop_wait_a_persons_pace() -> None:
    _LAST_READ.clear()
    now = {"t": 100.0}
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        now["t"] += seconds

    pace("shop.example", lambda: now["t"], sleep)
    now["t"] += 4.0
    pace("shop.example", lambda: now["t"], sleep)
    pace("other.example", lambda: now["t"], sleep)
    assert waits == [GOLD_PACE_S - 4.0]
    _LAST_READ.clear()


def test_the_extractor_reads_bold_label_rows() -> None:
    script = read_script("https://shop.example/p/1", 7)
    assert "querySelectorAll('b,strong')" in script


def _page(url: str) -> str:
    return json.dumps({"url": url, "title": "t", "text": "Body", "specs": [], "links": []})


def test_a_redirect_is_a_wrong_tab_unless_the_read_follows_it() -> None:
    landed = _page("https://news.example/login?next=/story")
    with pytest.raises(Reject, match="wrong tab"):
        read_page("https://news.example/story", _chrome_with(landed))
    view = read_page("https://news.example/story", _chrome_with(landed), follow=True)
    assert view.url == "https://news.example/login?next=/story"


def test_www_and_a_trailing_slash_are_the_same_page() -> None:
    view = read_page(
        "https://shop.example/item", _chrome_with(_page("https://www.shop.example/item/"))
    )
    assert view.url == "https://shop.example/item"
