"""A loader in a sidebar does not hold a read whose main body is already there.

Only the page's own main content is waited for: a progress bar under a related-articles
`aside` kept a complete article settling for eight seconds. Loaders in the main body, a busy
main region, a short main body and a full-page read keep their wait.
"""

import pytest

from conftest import PAGES
from hearth.config import Settings
from hearth.engine import Engine
from hearth.models import Document, ScrapeOptions

pytestmark = pytest.mark.browser

BODY = (
    "<p>All times here use the local time at the departure station. This page lists the trips "
    "scheduled for the next Saturday from the town center and the river landing. Visit our "
    "service desk for route maps and trip planning advice. Each traveler should arrive ten "
    "minutes before departure to check in with the group leader.</p>"
    "<p>There is room for six bicycles and five passengers in a wheelchair on every trip. "
    "Please make a reservation if you plan to bring your bicycle. Children younger than "
    "twelve months ride free when accompanied by a parent.</p>"
)
SIDEBAR_TEXT = "".join(
    f"<p>Related report {i}: harbour dredging schedule and notices.</p>" for i in range(20)
)
LATE = "Group 7013 departs from the river landing at 6 PM on Saturday."
# Takes the loader away and shows the text that was on the way.
FINISH = (
    "<script>setTimeout(() => {document.querySelectorAll('[data-loader]').forEach(e => "
    "e.remove()); document.querySelector('main').insertAdjacentHTML('beforeend', "
    f"'<p>{LATE}</p>')}}, 1500)</script>"
)
BAR = '<div data-loader role="progressbar" style="width:300px;height:80px">Loading...</div>'
OPTIONS = ScrapeOptions(fresh=True, fallback=False, browser_recovery=False, timeout_s=10)


async def read(url: str, *, max_s: float = 4.0, options: ScrapeOptions = OPTIONS) -> Document:
    settings = Settings(settle={"max_s": max_s}, http_first={"enabled": False})
    async with Engine(settings, passes=None) as engine:
        return await engine.scrape(url, options)


def page(main: str, extra: str = "") -> str:
    return f"<title>Departures</title><main><h1>Departures on Saturday</h1>{main}</main>{extra}"


@pytest.mark.parametrize(
    "sidebar",
    [
        f'<aside aria-label="Related articles">{BAR}</aside>',
        f'<div role="complementary">{BAR}</div>',
        f"<footer>{BAR}</footer>",
        f"<nav>{BAR}</nav>",
        '<aside data-loader aria-busy="true" style="min-height:60px"></aside>',
        '<aside><progress data-loader style="width:200px"></progress></aside>',
    ],
    ids=["aside", "complementary", "footer", "nav", "busy-aside", "progress-element"],
)
async def test_a_sidebar_loader_does_not_hold_a_read_with_a_substantive_main_body(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, sidebar: str
) -> None:
    monkeypatch.setitem(PAGES, "/sidebar-loader", page(BODY + sidebar))
    monkeypatch.setitem(PAGES, "/sidebar-control", page(BODY))
    held = await read(fixture_server + "/sidebar-loader")
    control = await read(fixture_server + "/sidebar-control")
    assert held.ok and control.ok
    assert held.diagnostics.settle_ms is not None and held.diagnostics.settle_ms < 2500
    # Nothing the page showed was lost by not waiting for the sidebar.
    assert "Children younger than twelve months ride free" in held.markdown
    assert held.markdown.replace("Loading...", "").strip() == control.markdown.strip()


async def test_a_loader_in_the_main_body_still_holds_after_a_long_introduction(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Length alone is no proof: the results table is still on the way.
    monkeypatch.setitem(PAGES, "/body-loader", page(BODY + BAR, FINISH))
    document = await read(fixture_server + "/body-loader")
    assert document.ok and LATE in document.markdown
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms >= 1400


async def test_a_busy_main_region_still_holds_the_read(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    finish = FINISH.replace("[data-loader]", "main")
    finish = finish.replace("e.remove()", "e.removeAttribute('aria-busy')")
    monkeypatch.setitem(
        PAGES,
        "/busy-main",
        "<title>Departures</title>"
        f'<main aria-busy="true"><h1>Departures on Saturday</h1>{BODY}</main>{finish}',
    )
    document = await read(fixture_server + "/busy-main")
    assert document.ok and LATE in document.markdown
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms >= 1400


async def test_a_short_main_body_still_waits_for_a_loader_in_its_sidebar(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The sidebar's own text does not make the main body substantive.
    sidebar = f'<aside aria-label="Related articles">{SIDEBAR_TEXT}{BAR}</aside>'
    monkeypatch.setitem(
        PAGES, "/short-main", page("<p>Trips are listed below.</p>" + sidebar, FINISH)
    )
    document = await read(fixture_server + "/short-main")
    assert document.ok and LATE in document.markdown
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms >= 1400


async def test_a_full_page_read_still_waits_for_a_sidebar_loader(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sidebar = f'<aside aria-label="Related articles">{BAR}</aside>'
    monkeypatch.setitem(PAGES, "/full-sidebar", page(BODY + sidebar, FINISH))
    document = await read(
        fixture_server + "/full-sidebar", options=OPTIONS.model_copy(update={"mode": "full"})
    )
    assert document.ok and LATE in document.markdown
    assert document.diagnostics.settle_ms is not None and document.diagnostics.settle_ms >= 1400
