"""A table whose rows hide behind a visible "show" control: the rows are content."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions

PROSE = (
    "<p>The harbour opened in spring and has grown ever since, according to the town record.</p>"
)


def read(body: str, mode: Mode = "main") -> Document:
    url = "https://example.org/report"
    html = f"<main><h1>Harbour</h1>{PROSE}{body}{PROSE.replace('harbour', 'quay')}</main>"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode))


_HIDDEN = 'style="display:none"'
_ROWS = (
    f"<tr {_HIDDEN}><th>Year</th><th>Berths</th></tr>"
    f"<tr {_HIDDEN}><td>1990</td><td>12</td></tr><tr {_HIDDEN}><td>2005</td><td>15</td></tr>"
)


def collapsible(
    toggle: str = "show", *, expanded: str = 'aria-expanded="false"', rows: str = _ROWS
) -> str:
    return (
        '<table class="wikitable mw-collapsible mw-collapsed"><tbody><tr><th colspan="2">'
        f'<span class="mw-collapsible-toggle" role="button" tabindex="0" {expanded}>'
        f'<a class="mw-collapsible-text" href="#">{toggle}</a></span>History of expansion</th></tr>'
        f"{rows}</tbody></table>"
    )


@pytest.mark.parametrize("mode", ["main", "full"])
def test_rows_behind_a_visible_toggle_are_read_and_the_toggle_label_is_not_glued(
    mode: Mode,
) -> None:
    text = read(collapsible(), mode).markdown
    assert "| History of expansion |" in text
    assert "| 1990 | 12 |" in text and "| 2005 | 15 |" in text and "| Year | Berths |" in text
    assert "show" not in text.lower()


def test_a_toggle_in_the_caption_counts_too() -> None:
    table = (
        f'<table><caption><button aria-expanded="false">expand</button>Berths by year</caption>'
        f"<tr {_HIDDEN}><td>1990</td><td>12</td></tr><tr {_HIDDEN}><td>2005</td><td>15</td></tr>"
        "</table>"
    )
    text = read(table).markdown
    assert "Berths by year" in text and "| 1990 | 12 |" in text
    assert "expand" not in text


def test_a_control_that_is_the_caption_itself_keeps_its_words() -> None:
    table = (
        '<table><tr><th colspan="2" role="button" aria-expanded="false">Berths by year</th></tr>'
        f"<tr {_HIDDEN}><td>1990</td><td>12</td></tr></table>"
    )
    text = read(table).markdown
    assert "Berths by year" in text and "| 1990 | 12 |" in text


@pytest.mark.parametrize(
    "table",
    [
        # No visible control: nothing says the rows are content.
        f"<table><tr><th>Berths by year</th></tr>{_ROWS}</table>",
        # The control points at something else on the page.
        collapsible(expanded='aria-expanded="false" aria-controls="elsewhere"'),
        # Already open: the rows are shown by the page itself.
        collapsible(expanded='aria-expanded="true"'),
        # A menu button that opens a popup is not a disclosure of the rows.
        collapsible(expanded='aria-expanded="false" aria-haspopup="menu"'),
        # A visible data row beside the control: the other rows are not all behind it.
        collapsible().replace("</tbody>", "<tr><td>1980</td><td>9</td></tr></tbody>"),
    ],
)
def test_hidden_rows_without_a_disclosure_of_their_own_stay_hidden(table: str) -> None:
    text = read(table).markdown
    assert "| 1990 | 12 |" not in text and "2005" not in text


@pytest.mark.parametrize(
    "wrapper",
    [
        '<div role="navigation" class="navbox">{}</div>',
        "<nav>{}</nav>",
        '<div role="dialog">{}</div>',
        '<div class="cookie-consent">{}</div>',
        '<div role="menu">{}</div>',
    ],
)
def test_navigation_menus_dialogs_and_consent_panels_stay_closed(wrapper: str) -> None:
    text = read(wrapper.format(collapsible())).markdown
    assert "1990" not in text and "Berths" not in text


def test_a_navigation_box_table_stays_closed_even_without_a_wrapper() -> None:
    table = collapsible().replace("wikitable mw-collapsible", "navbox mw-collapsible")
    assert "1990" not in read(table).markdown
