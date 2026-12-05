"""A reader can name the unmounted tabs and follow addresses actually supplied by the page."""

import pytest

from tests.unit.engine.test_collapsed_panels import read


def tab(label: str, state: str, attrs: str = "", tag: str = "div") -> str:
    return f'<{tag} role="tab" aria-selected="{state}" {attrs}>{label}</{tag}>'


def group(tabs: str, body: str = "<p>Attach the base plate.</p>", attrs: str = "") -> str:
    return f'<section><div role="tablist" {attrs}>{tabs}</div>{body}</section>'


def notices(markup: str) -> list[str]:
    doc = read("<main><h1>Assembly guide</h1>" + markup + "</main>")
    return [warning for warning in doc.diagnostics.warnings if warning.startswith("incomplete:")]


def test_overflow_keeps_real_tab_names_and_excludes_the_menu_and_measurement_copies() -> None:
    overflow = 'aria-hidden="true" aria-disabled="true"'
    tabs = (
        '<div style="visibility:hidden">Bench model / Upright model / Compact model</div>'
        + "<div>"
        + tab("Bench model", "false")
        + tab("Upright model", "true", overflow)
        + tab("Compact model", "false", overflow)
        + tab("Options", "true", 'aria-haspopup="menu" aria-controls="popup"')
        + "</div>"
    )
    (warning,) = notices(group(tabs))
    assert warning == "incomplete: tab content was not read for “Bench model”, “Compact model”."


def test_addresses_stay_with_their_labels_in_the_warning_and_native_links_in_markdown() -> None:
    tabs = (
        tab("Desk", "true")
        + tab("Shelf", "false", 'href="?view=shelf&amp;utm_source=ad"', "a")
        + tab("Wall", "false", 'data-url="/directions/wall"', "button")
        + tab("Floor", "false", 'data-value="FLOOR_VERSION"')
    )
    doc = read("<main><h1>Field guide</h1>" + group(tabs) + "</main>")
    (warning,) = [w for w in doc.diagnostics.warnings if "not read" in w]
    assert "“Shelf” (https://example.org/report?view=shelf)" in warning
    assert "“Wall” (https://example.org/directions/wall)" in warning
    assert "“Floor”." in warning and "FLOOR_VERSION" not in warning
    assert "[Shelf](https://example.org/report?view=shelf)" in doc.markdown


def test_only_unmounted_members_are_named_in_a_partly_bound_group() -> None:
    tabs = (
        tab("Desk", "true", 'aria-controls="shown"')
        + tab("Shelf", "false", 'aria-controls="packed"')
        + tab("Wall", "false", 'id="wall-tab"')
        + tab("Floor", "false", 'aria-controls="absent" href="?view=floor"', "a")
    )
    bodies = """
        <div role="tabpanel" id="shown"><p>Start here.</p></div>
        <div role="tabpanel" id="packed" hidden><p>Use two screws.</p></div>
        <div role="tabpanel" aria-labelledby="wall-tab" hidden><p>Use three screws.</p></div>"""
    doc = read("<main><h1>Mounting</h1>" + group(tabs, bodies) + "</main>")
    assert "Use two screws." in doc.markdown and "Use three screws." in doc.markdown
    assert [w for w in doc.diagnostics.warnings if w.startswith("incomplete:")] == [
        "incomplete: tab content was not read for “Floor” (https://example.org/report?view=floor)."
    ]


_PAIR = tab("Left", "true") + tab("Right", "false")
_LINKS = '<a aria-current="page" href="?item=1">First</a><a href="?item=2">Second</a>'
_PANELS = '<div role="tabpanel">West instructions.</div><div role="tabpanel" hidden>East.</div>'


@pytest.mark.parametrize(
    "markup",
    [
        pytest.param("<nav>" + group(_PAIR) + "</nav>", id="navigation"),
        pytest.param("<div>" + _PAIR + "</div><p>Other locations.</p>", id="no-tablist"),
        pytest.param(group(_PAIR.replace('role="tab"', 'role="button"')), id="toolbar-buttons"),
        pytest.param(
            group(_PAIR.replace('aria-selected="false"', 'aria-pressed="false"')),
            id="unknown-state",
        ),
        pytest.param('<div role="menu">' + group(_PAIR) + "</div>", id="menu"),
        pytest.param("<div>" + _LINKS + "</div><p>Results follow.</p>", id="query-pagination"),
        pytest.param(
            group(tab("EN", "true") + tab("FR", "false", 'hreflang="fr"', "a")), id="languages"
        ),
        pytest.param('<div role="grid">' + _LINKS + "</div><p>Featured.</p>", id="card-grid"),
        pytest.param('<ol aria-label="Breadcrumb"><li>' + _LINKS + "</li></ol>", id="breadcrumbs"),
        pytest.param(group(_PAIR, _PANELS), id="present-unbound-panels"),
        pytest.param(group(tab("Left", "true") + tab("Right", "true")), id="two-selected"),
        pytest.param(group(tab("Left", "false") + tab("Right", "false")), id="none-selected"),
        pytest.param(group(_PAIR, ""), id="no-reading-body"),
        pytest.param("<div hidden>" + group(_PAIR) + "</div>", id="hidden-widget"),
        pytest.param(
            group(
                tab("Left", "true")
                + tab("Right", "false", 'aria-hidden="true" aria-disabled="true"')
            ),
            id="disabled-without-overflow",
        ),
        pytest.param(
            group(
                _PAIR, "<p>Attach the base.</p><section><h2>Right</h2><p>Use bolts.</p></section>"
            ),
            id="section-already-in-page",
        ),
        pytest.param(group(tab("Left", "true") + tab("Left", "false")), id="duplicate-label"),
        pytest.param(group(_PAIR, attrs='aria-multiselectable="true"'), id="multiple-choice"),
    ],
)
def test_look_alikes_do_not_report_unread_tabs(markup: str) -> None:
    assert notices(markup) == []


def test_a_fragment_and_non_web_addresses_are_never_offered_as_another_read() -> None:
    tabs = (
        tab("Bench", "true")
        + tab("Wall", "false", 'href="#missing"', "a")
        + tab("Desk", "false", 'data-url="javascript:ignore()"')
        + tab("Shelf", "false", 'data-url="mailto:editor@example.org"')
    )
    (warning,) = notices(group(tabs))
    assert warning == "incomplete: tab content was not read for “Wall”, “Desk”, “Shelf”."


def test_link_wrapped_in_a_tab_survives_a_selected_table_and_stays_in_the_notice() -> None:
    tabs = tab("Standard", "true", 'aria-controls="price"', "button") + tab(
        '<a href="?size=tall">Tall</a>', "false"
    )
    table = (
        '<div id="price" role="tabpanel"><table><tr><th>Port</th><th>Cost</th></tr>'
        "<tr><td>Rim</td><td>25</td></tr></table></div>"
    )
    doc = read(
        "<main><h1>Port costs</h1>"
        + group(tabs, table, 'id="mount" aria-label="Mount"')
        + "</main>"
    )
    assert any(
        "“Tall” (https://example.org/report?size=tall)" in w for w in doc.diagnostics.warnings
    )
    assert "[Tall](https://example.org/report?size=tall)" in doc.markdown


def test_a_bound_empty_panel_keeps_its_address_without_a_second_warning() -> None:
    tabs = tab("Level", "true", 'aria-controls="level"') + tab(
        "Slope", "false", 'aria-controls="slope" href="?mount=slope"', "a"
    )
    body = (
        '<div role="tabpanel" id="level"><p>Use a flat stand.</p></div>'
        '<div role="tabpanel" hidden id="slope"></div>'
    )
    doc = read("<main><h1>Assembly</h1>" + group(tabs, body) + "</main>")
    assert [w for w in doc.diagnostics.warnings if w.startswith("incomplete:")] == [
        "incomplete: tab content was not read for “Slope” (https://example.org/report?mount=slope)."
    ]


def test_addressless_present_fragment_and_hidden_group_do_not_contribute_labels() -> None:
    tabs = (
        tab("Round", "true") + tab("Square", "false", 'href="#square"', "a") + tab("Oval", "false")
    )
    body = '<p>Roll a coil.</p><section id="square"><p>Square the edge.</p></section>'
    markup = group(tabs, body) + '<div aria-hidden="true">' + group(_PAIR) + "</div>"
    assert notices(markup) == ["incomplete: tab content was not read for “Oval”."]


def test_a_panel_before_its_own_tabs_and_a_second_widget_do_not_hide_the_missing_choice() -> None:
    tabs = tab("Bench", "true") + tab("Wall", "false", 'id="wall"') + tab("Desk", "false")
    widget = (
        '<section><div role="tabpanel" aria-labelledby="wall" hidden><p>Wall bolts.</p></div>'
        f'<div role="tablist">{tabs}</div><p>Bench bolts.</p>'
        '<div role="tablist"><button role="tab" aria-selected="true">Materials</button></div>'
        "<h2>Desk</h2><p>Unrelated inventory.</p></section>"
    )
    assert notices(widget) == ["incomplete: tab content was not read for “Desk”."]


def test_known_in_page_address_is_not_offered_as_a_different_version() -> None:
    tabs = tab("Soft", "true") + tab("Hard", "false", 'href="/report#hard"', "a")
    assert notices(group(tabs, '<p>Start here.</p><p id="hard">Alternate steps.</p>')) == []


def test_commands_in_a_pre_are_a_readable_body() -> None:
    assert notices(group(_PAIR, "<pre><code>measure --width</code></pre>")) == [
        "incomplete: tab content was not read for “Right”."
    ]


def test_explicit_zero_count_excludes_both_linked_and_addressless_tabs() -> None:
    tabs = (
        tab("Overview", "true")
        + tab("Reviews (0)", "false", 'aria-controls="absent" href="?view=reviews"', "a")
        + tab("0 items", "false")
        + tab("Fitting", "false")
    )
    assert notices(group(tabs)) == ["incomplete: tab content was not read for “Fitting”."]


def test_one_shared_panel_labelled_by_the_active_tab_contains_only_that_version() -> None:
    tabs = tab("Desk", "true", 'id="desk" aria-controls="pane"') + tab(
        "Wall", "false", 'aria-controls="pane" href="?view=wall"', "a"
    )
    panel = '<div role="tabpanel" id="pane" aria-labelledby="desk"><p>Stand it up.</p></div>'
    assert notices(group(tabs, panel)) == [
        "incomplete: tab content was not read for “Wall” (https://example.org/report?view=wall)."
    ]


def test_long_destinations_leave_the_labels_and_short_addresses_readable() -> None:
    tabs = (
        tab("Short", "true")
        + tab("Tall", "false", 'href="/' + "long" * 320 + '"', "a")
        + tab("Wide", "false", 'href="?fit=wide"', "a")
    )
    (warning,) = notices(group(tabs))
    assert "“Tall”" in warning and "“Wide” (https://example.org/report?fit=wide)" in warning
    assert "longlong" not in warning and "address" in warning
