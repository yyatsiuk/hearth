"""Older disclosure widgets: a control names its closed panel by `href` or `data-target` only."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import Node
from hearth.models import Document, Mode, ScrapeOptions


def _unboxed(node: Node) -> Node:
    return replace(node, rect=None, children=tuple(_unboxed(c) for c in node.children))


def _closed(node: Node) -> Node:
    """A captured tree gives a folded `collapse` box, and all inside it, no box."""
    words = node.attrs.get("class", "").split()
    folded = bool({"collapse", "navbar-collapse"} & set(words)) and not {"in", "show"} & set(words)
    if folded:
        return replace(_unboxed(node), styles={**node.styles, "display": "none"})
    return replace(node, children=tuple(_closed(c) for c in node.children))


def read(body: str, mode: Mode = "main") -> Document:
    url = "https://example.org/report"
    html = f"<main><h1>Field guide</h1>{body}<p>The end.</p></main>"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(replace(snapshot, root=_closed(snapshot.root)), ScrapeOptions(mode=mode))


def _item(name: str, control: str, inside: str, ident: str, box: str = "collapse") -> str:
    return (
        f'<div class="panel panel-default"><div class="panel-heading"><h4 class="panel-title">'
        f'<a class="toggle collapsed" {control} title="Click to expand">{name}</a></h4></div>'
        f'<div id="{ident}" class="panel-collapse {box}"><div class="panel-body">{inside}</div>'
        f"</div></div>"
    )


def _group(*items: str) -> str:
    return f'<div class="panel-group" id="folds">{"".join(items)}</div>'


OLD = 'data-toggle="collapse" data-parent="#folds" href="#{0}"'


@pytest.mark.parametrize("mode", ["main", "full"])
@pytest.mark.parametrize(
    "control",
    [
        OLD,
        'data-toggle="collapse" data-target="#{0}" href="#"',
        'data-bs-toggle="collapse" data-bs-target="#{0}" href="#"',
        'data-bs-toggle="collapse" href="#{0}"',
    ],
)
def test_closed_panels_named_without_aria_follow_their_titles(control: str, mode: Mode) -> None:
    doc = read(
        _group(
            _item("Soil", control.format("soil"), "<p>Use fine sand.</p>", "soil"),
            _item(
                "Depth",
                control.format("depth"),
                "<ul><li>Dig two metres.</li></ul><table><tr><td>Clay</td></tr></table>",
                "depth",
            ),
        ),
        mode,
    )
    text = doc.markdown
    order = ["Soil", "Use fine sand.", "Depth", "Dig two metres.", "Clay", "The end."]
    assert [text.index(word) for word in order] == sorted(text.index(word) for word in order)
    assert all(text.count(word) == 1 for word in order)
    assert not any("collapsed" in w for w in doc.diagnostics.warnings)


def test_a_named_panel_that_is_not_next_to_its_title_takes_the_title_along() -> None:
    text = read(
        '<h2><a data-toggle="collapse" href="#soil">Soil</a></h2>'
        '<h2><a data-toggle="collapse" href="#depth">Depth</a></h2>'
        '<div id="soil" class="collapse"><p>Use fine sand.</p></div>'
        '<div id="depth" class="collapse"><p>Dig two metres.</p></div>'
    ).markdown
    assert text.index("Soil") < text.index("Use fine sand.") < text.index("Depth")
    assert text.index("Depth") < text.index("Dig two metres.")
    assert text.count("Soil") == text.count("Depth") == 1


@pytest.mark.parametrize(
    "body",
    [
        # A navigation bar, in a nav element and as bare boxes.
        '<nav><button class="navbar-toggle collapsed" data-toggle="collapse" data-target="#top">'
        'Menu</button><div id="top" class="collapse navbar-collapse"><p>Hidden words.</p></div>'
        "</nav>",
        '<h2><a data-toggle="collapse" href="#top">Menu</a></h2>'
        '<div id="top" class="collapse navbar-collapse"><p>Hidden words.</p></div>',
        # No panel, or two panels.
        _item("Soil", OLD.format("nowhere"), "<p>Hidden words.</p>", "soil"),
        _item("Soil", 'data-toggle="collapse" data-target="#a, #b"', "<p>Hidden words.</p>", "a")
        + '<div id="b" class="collapse"><p>Hidden words.</p></div>',
        _item("Soil", 'data-toggle="collapse" data-target=".fold"', "<p>Hidden words.</p>", "a"),
        _item("Soil", OLD.format("a"), "<p>Hidden words.</p>", "a")
        + '<div id="a" class="collapse"><p>Hidden words.</p></div>',
        # A menu of links.
        _item("Places", OLD.format("a"), '<a href="/x">Hidden words</a>', "a"),
        # A control outside a heading, and a control that opens a popup.
        f'<a {OLD.format("a")}>Soil</a><div id="a" class="collapse"><p>Hidden words.</p></div>',
        _item("Soil", OLD.format("a") + ' aria-haspopup="true"', "<p>Hidden words.</p>", "a"),
        # A form, and a control that is not a link or a button.
        f"<form>{_item('Soil', OLD.format('a'), '<p>Hidden words.</p>', 'a')}</form>",
        '<h2><span data-toggle="collapse" data-target="#a">Soil</span></h2>'
        '<div id="a" class="collapse"><p>Hidden words.</p></div>',
    ],
)
def test_menus_and_controls_without_one_closed_panel_reveal_nothing(body: str) -> None:
    doc = read(body, "full")
    assert "Hidden words" not in doc.markdown
    assert not any("collapsed" in w for w in doc.diagnostics.warnings)


def test_an_open_panel_is_read_once() -> None:
    text = read(
        _group(_item("Soil", OLD.format("a"), "<p>Use fine sand.</p>", "a", "collapse in"))
    ).markdown
    assert text.count("Soil") == text.count("Use fine sand.") == 1


def test_an_empty_named_panel_is_reported_once() -> None:
    control = OLD.format("a") + ' aria-expanded="false"'
    doc = read(_group(_item("Soil", control, "<template>Later</template>", "a")))
    (message,) = (w for w in doc.diagnostics.warnings if "collapsed" in w)
    assert "1 collapsed section had" in message and "Soil" in message


def test_a_panel_named_both_ways_is_read_once_where_the_aria_control_puts_it() -> None:
    aria = 'aria-expanded="false" aria-controls="a"'
    text = read(
        f'<h2><a data-bs-toggle="collapse" data-bs-target="#a" {aria}>Soil</a></h2>'
        '<div id="a" class="collapse"><p>Use fine sand.</p></div>'
        '<h2><a data-toggle="collapse" href="#a">Soil again</a></h2>'
    ).markdown
    assert text.count("Use fine sand.") == 1
    assert text.index("Soil") < text.index("Use fine sand.") < text.index("Soil again")
