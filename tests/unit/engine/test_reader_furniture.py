"""Small native widgets, a consent notice and the end of a layout-table reading."""

import pytest

from tests.unit.engine.test_page_body import read

_TABLE = """
<table id="stock"><caption>Counts at closing time</caption>
<thead><tr><th><span>Bin</span></th><th>Count</th></tr></thead>
<tbody><tr><td>North</td><td>12</td></tr></tbody>
{footer}</table>
"""
_CONTROLS = """
<div><select id="limit" aria-controls="stock"><option selected>5</option></select>
<label for="limit">Rows shown</label></div>
<div><label for="find">Find a bin:</label><input id="find" type="search"
aria-controls="stock"></div>
"""


def test_table_widget_controls_and_repeated_footer_stay_out_of_data() -> None:
    foot = "<tfoot><tr><th>Bin</th><th><span>Count</span></th></tr></tfoot>"
    output = read(_CONTROLS + _TABLE.format(footer=foot)).markdown
    assert output.count("| Bin | Count |") == 1
    assert "Counts at closing time" in output and "| North | 12 |" in output
    assert "Find a bin:" not in output and "Rows shown\n" not in output


def test_footer_totals_and_values_beside_a_control_label_survive() -> None:
    foot = "<tfoot><tr><th>Bin</th><th>Count</th></tr><tr><th>Total</th><td>12</td></tr></tfoot>"
    output = read(
        '<div><label for="floor">Floor:</label><input id="floor"><span>Ground</span></div>'
        + _TABLE.format(footer=foot)
    ).markdown
    assert "Floor:" in output and "Ground" in output and "| Total | 12 |" in output
    assert output.count("| Bin | Count |") == 2


def test_unsectioned_column_headings_and_a_matching_data_row() -> None:
    head = "<tr><th scope='col'>Before</th><th scope='col'>After</th></tr>"
    same_data = "<tr><td>Before</td><td>After</td></tr>"
    doc = read(f"<table><tbody>{head}{same_data}</tbody><tfoot>{head}</tfoot></table>")
    assert doc.markdown.count("| Before | After |") == 2


_POLICY = (
    '<span><a href="/privacy">Privacy</a> | <a href="/help">Help</a> | '
    '<a href="/terms">Terms of service</a> | <a href="/contact">Contact</a></span>'
)
_FORM = '<form action="/lookup">Search: <input type="text" name="q"></form>'


def test_unmarked_policy_links_and_empty_search_form_after_a_list() -> None:
    # An old layout table can be the whole page, with no H1 or article landmark.
    page = (
        "<table><tr><td><p>A public list of recent harbour arrivals.</p></td></tr>"
        f"<tr><td><center>{_POLICY}<br>{_FORM}</center></td></tr></table>"
    )
    output = read(page).markdown
    assert "harbour arrivals" in output
    assert "[Privacy]" not in output and "Search:" not in output


def test_an_articles_final_resource_links_and_policy_rows_followed_by_prose_survive() -> None:
    article = "<article><h1>How to use the register</h1><p>Consult these resources.</p>"
    assert "[Privacy]" in read(article + _POLICY + "</article>").markdown
    unmarked = "<h1>What the register publishes</h1><p>Each rule has its own document.</p>"
    assert "[Privacy]" in read(unmarked + "<h2>Source documents</h2>" + _POLICY).markdown
    assert (
        "[Privacy]" in read("<p>Policy index</p>" + _POLICY + "<p>Last updated May.</p>").markdown
    )


def test_search_prompt_beside_a_populated_field_is_not_orphaned() -> None:
    doc = read("<p>Harbour arrivals</p>" + _FORM.replace('name="q"', 'name="q" value="tugs"'))
    assert "Search:" in doc.markdown


@pytest.mark.parametrize("position", ["static", "fixed"])
def test_laid_out_cookie_choice_with_aria_hidden_does_not_become_article_text(
    position: str,
) -> None:
    notice = (
        f'<section role="alertdialog" aria-hidden="true" style="position:{position}">'
        "<h2>Tracking choices</h2><p>Cookies are used to track visits. "
        '<a href="/privacy">Privacy notice</a></p><button>Accept</button>'
        "<button>Decline</button></section>"
    )
    article = (
        "<main><h1>Cookie policy</h1><p>Our bakery records delivery preferences for "
        "thirty days.</p></main>"
    )
    output = read(notice + article, title="Cookie policy").markdown
    assert "thirty days" in output and "Cookie policy" in output
    assert "Tracking choices" not in output and "Privacy notice" not in output


@pytest.mark.parametrize("landmark", ["main", 'div role="main"'])
def test_authored_instructions_keep_their_final_links_inside_main(landmark: str) -> None:
    body = (
        f"<{landmark}><h1>Close an account</h1><p>Use these pages to request removal.</p>"
        f"{_POLICY}</{landmark.split(maxsplit=1)[0]}>"
    )
    assert "[Privacy]" in read(body).markdown


@pytest.mark.parametrize(
    "field",
    [
        '<label><span>Find a crate:</span><input type="search"></label>',
        '<p><label for="find">Find a crate:</label><input id="find" type="search"></p>',
    ],
)
def test_empty_native_search_widget_keeps_its_label_out_of_the_reading(field: str) -> None:
    output = read("<main><h1>Harbour</h1><p>Only three crates arrived.</p>" + field + "</main>")
    assert "Only three crates arrived." in output.markdown
    assert "Find a crate:" not in output.markdown


@pytest.mark.parametrize(
    "field",
    ['<input id="response" type="email">', '<textarea id="response"></textarea>'],
)
def test_empty_prompt_in_feedback_form_does_not_follow_the_article(field: str) -> None:
    body = (
        "<main><h1>Crate sizes</h1><p>Wide crates fit two trays.</p>"
        f'<form><p><label for="response">Your response:</label>{field}</p></form></main>'
    )
    assert "Your response:" not in read(body).markdown
