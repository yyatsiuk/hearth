"""Selection state scopes a retained result, with no guessed or private values."""

from datetime import UTC, datetime

import pytest

from hearth.connected_browser.protocol import Capture
from hearth.connected_browser.reader import document_from_capture
from hearth.engine.direct.client import RawResource
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import Mode, ScrapeOptions

_TABLE = """
<table id="rates"><thead><tr><th>Route</th><th>Rate</th></tr></thead>
<tbody><tr><td>West</td><td>$18</td></tr><tr><td>East</td><td>$20</td></tr></tbody></table>
"""
_DROPDOWN = """
<div><button type="button">Off-peak fares</button><div hidden>
    <ul role="listbox" aria-labelledby="fare-label">
        <li role="option" aria-selected="true">Off-peak fares</li>
        <li role="option" aria-selected="false">Holiday fares</li>
    </ul>
</div><span id="fare-label" hidden>Select fare type</span></div>
"""


def _snapshot(markup: str) -> PageSnapshot:
    return layout_free_snapshot(
        RawResource("about:blank", "about:blank", 200, {}, markup.encode(), datetime.now(UTC))
    )


def _read(markup: str, mode: Mode = "main") -> str:
    return to_markdown(distill(_snapshot(markup), mode).tree)


@pytest.mark.parametrize("mode", ["main", "full"])
def test_closed_listbox_needs_matching_visible_trigger_and_local_results(mode: Mode) -> None:
    markup = f"""
    <main><h1>Route fares</h1>
    <footer>{_DROPDOWN.replace("fare-label", "footer-label").replace("Off-peak", "Footer")}</footer>
    <section>{_DROPDOWN}{_TABLE}</section></main>
    """
    markdown = _read(markup, mode)
    assert markdown.count("Current selections: Fare type: Off-peak fares") == 1
    assert markdown.index("Fare type: Off-peak fares") < markdown.index("| Route | Rate |")
    assert "Holiday fares" not in markdown
    assert "Footer fares" not in markdown
    assert "Current selections:" not in _read(
        markup.replace(">Off-peak fares</button>", ">Pick</button>"), mode
    )


def test_native_and_pressed_choices_are_bound_to_the_results() -> None:
    markdown = _read(f"""
    <main><h1>Route fares</h1><section>
    <label for="period">Period</label>
    <select id="period"><option>Winter</option><option selected>Spring</option></select>
    <fieldset><legend>Payment</legend>
      <label><input name="pay" type="radio" checked>Cash</label>
      <label><input name="pay" type="radio">Invoice</label>
    </fieldset>
    <button aria-pressed="true" aria-controls="rates">Discounts only</button>
    <button aria-pressed="true">Save for later</button>
    {_TABLE}</section></main>""")
    assert "Current selections: Period: Spring · Payment: Cash · Discounts only: On" in markdown
    assert "Winter" not in markdown
    assert "Invoice" not in markdown
    assert "Save for later" not in markdown


def test_selected_tab_goes_before_its_panel_and_does_not_repeat_its_caption() -> None:
    markup = f"""
    <main><h1>Route fares</h1>
    <nav><a href="/next">Navigation</a></nav>
    <div role="tablist" aria-label="Passenger type">
      <button role="tab" aria-selected="true" aria-controls="adult">Adult</button>
      <button role="tab" aria-selected="false" aria-controls="child">Child</button>
    </div>
    <div id="adult" role="tabpanel">{_TABLE}</div>
    <div id="child" role="tabpanel" hidden><p>Separate fare information.</p></div>
    </main>"""
    assert "Current selections: Passenger type: Adult\n\n| Route | Rate |" in _read(markup)
    assert "### Child\n\nSeparate fare information." in _read(markup)
    assert "Passenger type: Child" not in _read(markup)
    assert "Current selections:" not in _read(markup.replace(_TABLE, "<p>Just prose</p>"))
    assert "Current selections:" not in _read(markup.replace(_TABLE, "<h2>Adult</h2>" + _TABLE))


def test_prefilled_results_fields_skip_search_auth_hidden_and_unlabelled_values() -> None:
    markdown = _read(f"""
    <main><h1>Route fares</h1>
    <section><form>
      <label>Origin <input value="River City"></label>
      <label>Departure <input type="date" value="2027-02-05"></label>
      <label>Return <input type="date"></label>
      <label>Destination <input name="csrf_token" value="Excluded token"></label>
      <label>Search <input type="search" value="Excluded query"></label>
      <label>Session code <input type="hidden" value="Excluded session"></label>
      <input type="date" value="2029-01-01">
    </form>
    <form><label>Origin <input value="Excluded login"></label><input type="password"></form>
    {_TABLE}</section></main>""")
    assert "Current selections: Origin: River City · Departure: 2027-02-05" in markdown
    assert "Excluded" not in markdown
    assert "2029-01-01" not in markdown


def test_combobox_exposes_text_value_for_a_priced_product() -> None:
    assert "Current selections: Capacity: 256 GB" in _read("""
    <main><h1>Travel recorder</h1><section>
      <div role="combobox" aria-label="Capacity" aria-valuetext="256 GB"></div>
      <p><span itemprop="price">$120</span></p>
    </section></main>
    """)


def test_connected_read_keeps_omitting_selection_values(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot(f"""
    <main><h1>Route fares</h1>
    <label>Period <select><option selected>Private period</option></select></label>
    <div role="combobox" aria-label="Destination" aria-valuetext="Private selection"></div>
    <textarea>Private draft</textarea>
    {_TABLE}</main>""")
    monkeypatch.setattr("hearth.connected_browser.reader.decode_snapshot", lambda *a, **k: snapshot)
    capture = Capture.model_construct(
        id="fixture",
        url=snapshot.url,
        final_url=snapshot.final_url,
        snapshot={"documents": [{"nodes": {}}]},
    )
    markdown = document_from_capture(capture, ScrapeOptions()).markdown
    assert "| Route | Rate |" in markdown
    assert "Period" in markdown
    assert "Private" not in markdown
    assert "Current selections:" not in markdown


def test_snapshot_ignores_conflicting_labels_and_fields_in_an_unrelated_section() -> None:
    markdown = _read(f"""
    <main><h1>Route fares</h1>
    <section><h2>Trip planner</h2><label>Origin <input value="Other City"></label></section>
    <section><h2>Published rates</h2>
      <label>Currency <select><option selected>USD</option></select></label>
      <label>Currency <select><option selected>CAD</option></select></label>
      <button aria-pressed="true">Off-peak only</button>
      {_TABLE}
    </section></main>""")
    assert "Current selections: Off-peak only: On" in markdown
    assert all(value not in markdown for value in ("Other City", "USD", "CAD"))


def test_snapshot_bounds_the_selection_line() -> None:
    controls = "".join(
        f"<label>Period {index}<select><option selected>Spring</option></select></label>"
        for index in range(12)
    )
    markdown = _read(f"<main><h1>Route fares</h1>{controls}{_TABLE}</main>")
    lines = [line for line in markdown.splitlines() if line.startswith("Current selections:")]
    assert len(lines) == 1
    assert lines[0].count(": Spring") == 5
    assert len(lines[0].split()) <= 32 and len(lines[0]) <= 180


def test_selected_listbox_can_scope_a_native_list_without_repeating_options() -> None:
    markdown = _read("""
    <main><h1>Route fares</h1>
      <ol role="listbox" aria-label="Period">
        <li role="option" aria-selected="true">Spring<span hidden>Private detail</span></li>
        <li role="option" aria-selected="false">Winter</li>
      </ol>
      <ul id="fares" aria-label="Fares">
        <li><a href="mailto:river-route">River shuttle</a> $18</li>
        <li><a href="mailto:forest-route">Forest shuttle</a> $20</li>
      </ul>
    </main>""")
    assert "Current selections: Period: Spring" in markdown
    assert all(value not in markdown for value in ("Winter", "Private detail"))


def test_placeholder_and_credential_fields_do_not_contribute_values() -> None:
    markdown = _read(f"""
    <main><h1>Route fares</h1>
      <label>Period <select><option disabled value="" selected>Select period…</option>
        <option>Spring</option></select></label>
      <label>From <input autocomplete="one-time-code" value="verifyA13"></label>
      {_TABLE}
    </main>""")
    assert "Current selections:" not in markdown
    assert "verifyA13" not in markdown


def test_explicit_closed_picker_label_and_numeric_date_range() -> None:
    markdown = _read(f"""
    <main><h1>Route fares</h1><section>
      <span id="fare-type">Fare type</span>
      <button role="combobox" aria-labelledby="fare-type" aria-controls="options"
              aria-expanded="false">Off-peak</button>
      <ul id="options" role="listbox" hidden>
        <li role="option" aria-selected="true">Off-peak</li>
      </ul>
      <label>Date range <input value="03/05/2027 - 03/09/2027"></label>
      <label>Origin <input role="searchbox" value="Unrelated query"></label>
      <form action="/login"><label>Region <select><option selected>Profile region</option></select>
      </label></form>
      {_TABLE}
    </section></main>""")
    assert (
        "Current selections: Fare type: Off-peak · Date range: 03/05/2027 - 03/09/2027" in markdown
    )
    assert all(value not in markdown for value in ("Unrelated query", "Profile region"))


def test_prices_in_native_pickers_are_not_independent_results() -> None:
    markup = """
    <main><h1>Recorder</h1><div role="listbox" aria-label="Capacity">
        <div role="option" aria-selected="true">256 GB <span itemprop="price">$18</span></div>
        <div role="option">512 GB <span itemprop="price">$20</span></div>
    </div></main>
    """
    markdown = _read(markup)
    assert "Current selections:" not in markdown
    assert "$18" in markdown and "$20" in markdown


@pytest.mark.parametrize("card_tag", ["li", "div", "article"])
def test_item_picker_cannot_scope_repeated_results(card_tag: str) -> None:
    list_tag = "ul" if card_tag == "li" else "div"
    item_role = ' role="listitem"' if card_tag == "div" else ""
    badge = "<span>Sale</span>" if card_tag == "article" else ""
    markdown = _read(f"""
    <main><h1>Equipment</h1>
      <label>Sort by
        <select aria-controls="results"><option selected>Price ascending</option></select>
      </label>
      <{list_tag} id="results" role="list">
        <{card_tag} id="first-item"{item_role}>
          {badge}<h2><a href="mailto:river-desk">River desk</a></h2><p>$18</p>
          <div role="combobox" aria-label="Finish" aria-valuetext="Walnut"
            aria-controls="results"></div>
        </{card_tag}>
        <{card_tag}{item_role}><h2><a href="mailto:forest-desk">Forest desk</a></h2>
          <p>$20</p>
        </{card_tag}>
        <{card_tag}{item_role}><h2><a href="mailto:hill-desk">Hill desk</a></h2>
          <p>$23</p>
        </{card_tag}>
      </{list_tag}>
    </main>""")
    assert "Current selections: Sort by: Price ascending" in markdown
    assert "Finish: Walnut" not in markdown


def test_detached_picker_bound_to_an_item_cannot_scope_the_list() -> None:
    markdown = _read(f"""
    <main><h1>Equipment</h1>
      <ul><li><span id="finish">Finish</span> River desk</li><li>Forest desk</li></ul>
      <div role="combobox" aria-labelledby="finish" aria-valuetext="Walnut"
        aria-controls="rates"></div>
      {_TABLE}
    </main>""")
    assert "Current selections:" not in markdown


@pytest.mark.parametrize(
    "label",
    [
        "<span>More options</span><span>Walnut</span>",
        "<span>Finish</span><br><span>Walnut</span>",
        "Selected finish Walnut",
        "More optionsWalnut",
    ],
)
def test_a_label_cannot_be_glued_to_another_label_or_to_the_value(label: str) -> None:
    markdown = _read(f"""
    <main><h1>Equipment</h1>
      <span id="finish">{label}</span>
      <div role="combobox" aria-labelledby="finish" aria-valuetext="Walnut"></div>
      {_TABLE}
    </main>""")
    assert "Current selections:" not in markdown


def test_linked_closed_sort_panel_scopes_its_results_section() -> None:
    markup = f"""
    <main><h1>Equipment</h1><div>
      <div><a href="#results">Skip to results</a><ul>
        <li><h2><button aria-controls="sort-panel" aria-expanded="false">Sort</button></h2>
          <div role="region" id="sort-panel" hidden>
            <fieldset><legend>Sort</legend>
              <label><input type="radio" name="sort">Best match</label>
              <label><input type="radio" name="sort" checked>Price ascending</label>
            </fieldset>
          </div>
        </li>
        <li><h2><button aria-controls="filter-panel" aria-expanded="false">Condition</button></h2>
          <div role="region" id="filter-panel" hidden></div>
        </li>
      </ul></div>
      <section id="results">{_TABLE}</section>
    </div></main>"""
    markdown = _read(markup)
    assert "Current selections: Sort: Price ascending\n\n| Route | Rate |" in markdown
    assert "Best match" not in markdown
    assert "Current selections:" not in _read(markup.replace('href="#results"', 'href="#other"'))
    assert "Current selections:" not in _read(markup.replace("<legend>Sort", "<legend>Period"))
    assert "Current selections:" not in _read(
        markup.replace(
            '<label><input type="radio" name="sort" checked>',
            '<label hidden><input type="radio" name="sort" checked>',
        )
    )
    assert "Current selections:" not in _read(
        markup.replace(
            '<h2><button aria-controls="sort-panel"',
            '<h2><a href="mailto:river-desk">River desk</a><button aria-controls="sort-panel"',
        )
    )


def test_item_owns_popup_wrapper_with_no_control_role() -> None:
    markdown = _read(f"""
    <main><h1>Equipment</h1>
      <ul><li>River desk <button aria-controls="popup">More options</button></li>
          <li>Forest desk</li></ul>
      <div id="popup"><div role="combobox" aria-label="Finish" aria-valuetext="Walnut"
        aria-controls="rates"></div></div>
      {_TABLE}
    </main>""")
    assert "Current selections:" not in markdown
