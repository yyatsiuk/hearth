"""A list shows everything the page put in it, not only its `<li>` items.

HTML allows only items in a list, but browsers show whatever is there: collapsed sections with
their tables, links without items, items inside a wrapper element.
"""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.extract.distiller import distill
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import Node
from tests.unit.engine.test_extraction import md, n


def _page(listing: str) -> str:
    prose = "".join(
        f"<p>Paragraph {i}. The harbour office keeps a ledger of every vessel and its berth.</p>"
        for i in range(6)
    )
    markup = (
        f"<!doctype html><html><body><main><h1>Ledger</h1>{prose}{listing}</main></body></html>"
    )
    raw = RawResource("about:blank", "about:blank", 200, {}, markup.encode(), datetime.now(UTC))
    return to_markdown(distill(layout_free_snapshot(raw)).tree)


def test_collapsed_sections_in_a_list_keep_their_tables() -> None:
    section = (
        "<details><summary>{0}</summary><table><tr><td>{0} rate</td><td>4.2</td></tr>"
        "<tr><td>{0} share</td><td>9</td></tr></table></details>"
    )
    markdown = _page(f"<ul>{section.format('Harbour')}{section.format('River')}</ul>")
    for name in ("Harbour", "River"):
        assert f"<summary>{name}</summary>" in markdown
        assert f"| {name} rate | 4.2 |" in markdown
        assert f"| {name} share | 9 |" in markdown


@pytest.mark.parametrize("wrapper", ["div", "span", "x-item"])
def test_items_inside_a_wrapper_are_items(wrapper: str) -> None:
    items = "".join(f"<{wrapper}><li>{name}</li></{wrapper}>" for name in ("Red", "Grey"))
    assert "\n- Red\n- Grey" in _page(f"<ul>{items}</ul>")


def test_wrapped_items_keep_their_numbers() -> None:
    listing = n("ol", "", n("li", "Red"), n("div", "", n("li", "Grey"), n("li", "Brown")))
    assert md(listing) == "1. Red\n2. Grey\n3. Brown"


def test_a_link_around_an_item_links_the_item() -> None:
    listing = "<ul><a href='https://example.org/red'><li>Red berths</li></a><li>Grey</li></ul>"
    assert "- [Red berths](https://example.org/red)\n- Grey" in _page(listing)


def test_a_list_beside_an_item_nests_under_it() -> None:
    nested = n("ul", "", n("li", "Fox"), n("li", "Wolf"))
    assert md(n("ul", "", n("li", "Red"), nested, n("li", "Grey"))) == (
        "- Red\n  - Fox\n  - Wolf\n- Grey"
    )
    assert md(n("ol", "", n("li", "Red"), nested, n("li", "Grey"))) == (
        "1. Red\n   - Fox\n   - Wolf\n2. Grey"
    )


def test_a_list_with_no_item_before_it_stands_alone() -> None:
    assert md(n("ul", "", n("ul", "", n("li", "Fox"), n("li", "Wolf")))) == "- Fox\n- Wolf"


def test_text_between_items_stands_between_them() -> None:
    listing = n("ul", "", n("h3", "Boats"), n("li", "Red"), n("p", "Kept inland."), n("li", "Grey"))
    assert md(listing) == "### Boats\n\n- Red\n\nKept inland.\n\n- Grey"


def test_numbering_continues_after_text_between_items() -> None:
    listing = n("ol", "", n("li", "Red"), n("p", "Kept inland."), n("li", "Grey"))
    assert md(listing) == "1. Red\n\nKept inland.\n\n2. Grey"


def test_a_list_of_bare_links_keeps_each_link() -> None:
    links = (
        "<a href='https://example.org/a'>Red berths</a> <a href='https://example.org/b'>Grey</a>"
    )
    markdown = _page(f"<ul>{links}</ul>")
    assert "[Red berths](https://example.org/a) [Grey](https://example.org/b)" in markdown


def test_space_between_items_adds_nothing() -> None:
    space = n("#text", "\n  ")
    assert md(n("ul", "", space, n("li", "Red"), space, n("li", "Grey"))) == "- Red\n- Grey"


def test_a_bullet_that_shows_nothing_is_not_written() -> None:
    def box() -> Node:
        return n("input", "", type="checkbox")

    done = n("input", "", type="checkbox", checked="")
    inner = n("ul", "", n("li", "", box()), n("li"))
    items = (n("li"), n("li", "", box()), n("li", "", done, n("b", "Paint")), n("li", "", inner))
    assert md(n("ul", "", *items, n("li", "Paint the pier"))).split("\n") == [
        "- [x] **Paint**",
        "- Paint the pier",
    ]
    assert "2. Paint the pier" in md(n("ol", "", n("li"), n("li", "Paint the pier")))
