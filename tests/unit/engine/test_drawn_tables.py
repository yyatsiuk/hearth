"""Claims about drawn tables are based on visible rows and trustworthy totals."""

from dataclasses import replace

from hearth.engine.document.assemble import from_snapshot
from hearth.engine.extract.drawn_tables import normalize_div_table
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.engine.snapshot.split_grid import join_split_rows
from hearth.models import ScrapeOptions
from hearth.output.document import render_header

BOX = Rect(100, 200, 600, 40)
URL = "https://example.com/records"


def el(tag: str, *children: Node | str, **attrs: str) -> Node:
    return Node(
        tag,
        attrs=attrs,
        rect=BOX,
        children=tuple(
            Node("#text", text=c, rect=BOX) if isinstance(c, str) else c for c in children
        ),
    )


def table(*rows: Node, **attrs: str) -> Node:
    return el(
        "table",
        el("thead", el("tr", el("th", "Instance"), el("th", "Rate"))),
        el("tbody", *rows),
        **attrs,
    )


def read(*children: Node, url: str = URL) -> str:
    doc = from_snapshot(PageSnapshot(url, url, el("body", *children), 200), ScrapeOptions())
    return render_header(doc) + "\n" + doc.markdown


def test_aria_grid_has_headers_cells_and_a_truthful_total() -> None:
    grid = el(
        "div",
        el(
            "div",
            el("div", "Instance", role="columnheader"),
            el("div", "Rate", role="columnheader"),
            role="row",
            **{"aria-rowindex": "1"},
        ),
        el(
            "div",
            el("a", "Small", role="gridcell", href="/small"),
            " ",
            el("div", "$12", role="gridcell"),
            role="row",
            **{"aria-rowindex": "2"},
        ),
        role="grid",
        **{"aria-rowcount": "1233"},
    )
    reply = read(el("main", el("h1", "Rates"), grid))
    assert (
        "| Instance | Rate |\n| --- | --- |\n| [Small](https://example.com/small) | $12 |" in reply
    )
    assert "1 of 1,232 rows captured" in reply.split("# Rates")[0]


def test_own_hidden_rows_inside_a_revealable_panel_do_not_emit_checkboxes() -> None:
    hidden = replace(
        el(
            "tr",
            el("td", el("input", type="checkbox")),
            el("td", "Different filter"),
            style="display: none;",
        ),
        rect=None,
    )
    reply = read(
        el(
            "main",
            el("div", table(hidden, el("tr", el("td", "Small"), el("td", "$12"))), role="tabpanel"),
        )
    )
    assert "| Small | $12 |" in reply
    assert "[ ]" not in reply
    assert "Different filter" not in reply


def test_header_only_or_blank_data_slot_is_reported_as_not_captured() -> None:
    reply = read(el("main", el("h1", "Benchmark"), table(el("tr", el("td"), el("td")))))
    assert "Table not captured" in reply.split("# Benchmark")[0]
    assert "| Instance | Rate |" not in reply
    assert "Table not captured" not in read(
        el("main", el("h1", "Filtered results"), el("p", "No results found."), table())
    )


def test_pager_with_range_and_linked_load_more() -> None:
    rows = table(el("tr", el("td", "Small"), el("td", "$12")), id="pricing")
    reply = read(
        el(
            "main",
            el("h1", "Rates"),
            rows,
            el("p", "Showing 1 to 1 of 57 entries"),
            el("button", "Next", **{"aria-controls": "pricing"}),
        )
    )
    assert "1 of 57 rows captured" in reply
    assert "pager" in reply
    listings = el("ul", el("li", "One"), el("li", "Two"))
    reply = read(
        el(
            "main",
            el("h1", "Jobs"),
            el("section", listings, el("nav", el("button", "Next", **{"aria-label": "Next page"}))),
        )
    )
    assert "2 items captured; total unknown" in reply
    assert "total unknown" not in read(
        el(
            "main",
            el(
                "section",
                listings,
                el("nav", el("button", "Next", **{"aria-label": "Next page", "disabled": ""})),
            ),
        )
    )


def test_citation_summary_survives_main_without_the_rest_of_its_rail() -> None:
    rail = el(
        "div",
        el("h2", "Cited by"),
        el(
            "table",
            el("tr", el("th"), el("th", "All"), el("th", "Since 2021")),
            el("tr", el("td", "Citations"), el("td", "1234"), el("td", "450")),
            el("tr", el("td", "h-index"), el("td", "22"), el("td", "15")),
            el("tr", el("td", "i10-index"), el("td", "44"), el("td", "10")),
        ),
        el("p", "Create alert"),
        role="navigation",
    )
    main = el("main", el("h1", "A Researcher"), el("p", "Research and publications. " * 20))
    reply = read(rail, main)
    assert "| h-index | 22 | 15 |" in reply
    assert "Create alert" not in reply


def test_a_rendered_cell_link_and_empty_pricing_cell_keep_column_alignment() -> None:
    grid = el(
        "div",
        el(
            "div",
            el("div", "Name", role="columnheader"),
            el("div", "Rate", role="columnheader"),
            role="row",
        ),
        el(
            "div",
            el("div", el("a", "Sundown", href="/sundown"), role="gridcell"),
            el("div", role="gridcell"),
            role="row",
        ),
        role="grid",
    )
    assert "| [Sundown](https://example.com/sundown) |  |" in read(grid)


def test_column_groups_keep_the_subheadings_over_their_values() -> None:
    def header(value: str, **attrs: str) -> Node:
        return el("div", value, role="columnheader", **attrs)

    grid = el(
        "div",
        el("div", header("Rates", **{"aria-colspan": "2"}), role="row"),
        el("div", header("Fixed"), header("Spot"), role="row"),
        el("div", el("div", "$12", role="gridcell"), el("div", "$8", role="gridcell"), role="row"),
        role="grid",
    )
    assert "| Rates / Fixed | Rates / Spot |\n| --- | --- |\n| $12 | $8 |" in read(grid)


def test_bottom_of_fetched_window_is_not_the_end_of_the_table() -> None:
    def row(value: int) -> Node:
        return replace(
            el(
                "tr",
                el("td", f"Route {value}"),
                el("td", "$20"),
                **{
                    "data-index": str(value),
                    "style": f"transform: translateY({30 * value}px)",
                },
            ),
            styles={"position": "absolute"},
        )

    report = el("p", "Fetched ", "2", " of ", "200", " total rows.")
    assert "2 of 200 rows captured" in read(
        el("main", el("section", table(row(0), row(1)), report))
    )


def test_price_and_unit_can_be_tooltip_labels_in_table_cells() -> None:
    help_attrs = {"class": "inline cursor-help"}
    row = el(
        "tr",
        el("td", "Example 5"),
        el(
            "td",
            el("button", "$3", **help_attrs),
            " / ",
            el("button", "MTok", **help_attrs),
        ),
    )
    reply = read(el("main", table(row), el("button", "Outside control", **help_attrs)))
    assert "| Example 5 | $3 / MTok |" in reply
    assert "Outside control" not in reply


def test_schedule_rows_with_text_remain_readable_in_tabs() -> None:
    schedule = replace(
        el("tr", el("td", "Broadway"), el("td", "7:51am"), style="display:none"),
        rect=None,
    )
    reply = read(el("main", el("div", table(schedule), role="tabpanel")))
    assert "| Broadway | 7:51am |" in reply


def test_manual_chapter_links_do_not_page_the_nearby_lists() -> None:
    def chapter(name: str, destination: str) -> Node:
        return el(
            "section",
            el("div", el("a", "Next page", href=destination, rel="next")),
            el("ul", el("li", "One"), el("li", "Two")),
            id=name,
        )

    reply = read(
        el("h1", "Guide"),
        chapter("intro", "#usage"),
        chapter("usage", URL + "#examples"),
        chapter("examples", "records#intro"),
    )
    assert "source pager" not in reply


def test_two_paged_lists_get_one_pager_hint_without_merging_their_counts() -> None:
    def results(*names: str) -> Node:
        return el(
            "section",
            el("ul", *(el("li", name) for name in names)),
            el("a", "Next page", href="?page=2", rel="next"),
        )

    reply = read(el("main", el("h1", "Listings"), results("One"), results("Two", "Three")))
    assert reply.count("use the source pager") == 1
    assert "3 items captured" not in reply


def test_css_and_horizontal_div_tables_emit_markdown_tables() -> None:
    def styled(tag: str, display: str, *children: Node | str, rect: Rect = BOX) -> Node:
        return Node(
            tag,
            rect=rect,
            styles={"display": display},
            children=tuple(
                Node("#text", text=c, rect=rect) if isinstance(c, str) else c for c in children
            ),
        )

    css_table = styled(
        "div",
        "table",
        styled(
            "div",
            "table-row",
            styled("div", "table-cell", "Quantity (pieces)"),
            styled("div", "table-cell", "1 - 500"),
            styled("div", "table-cell", "> 500"),
        ),
        styled(
            "div",
            "table-row",
            styled("div", "table-cell", "Lead time (days)"),
            styled("div", "table-cell", "15"),
            styled("div", "table-cell", "To be negotiated"),
        ),
    )
    reply = read(el("main", el("h1", "Bottle"), el("h2", "Lead time"), css_table))
    assert "| Quantity (pieces) | 1 - 500 | \\> 500 |" in reply
    assert "| Lead time (days) | 15 | To be negotiated |" in reply

    def row(y: float, *values: str) -> Node:
        cells = tuple(
            Node(
                "div",
                rect=Rect(100 + i * 160, y, 150, 32),
                children=(Node("#text", text=v, rect=Rect(100 + i * 160, y, 150, 32)),),
            )
            for i, v in enumerate(values)
        )
        return Node("div", rect=Rect(100, y, 640, 32), children=cells)

    flex_table = Node(
        "div",
        rect=Rect(100, 200, 640, 64),
        children=(
            row(200, "Quantity (pieces)", "1 - 100", "101 - 500", "> 500"),
            row(236, "Lead time (days)", "7", "15", "25"),
        ),
    )
    reply2 = read(el("main", el("h1", "Bottle"), el("h2", "Lead time"), flex_table))
    assert "| Quantity (pieces) | 1 - 100 | 101 - 500 | \\> 500 |" in reply2
    assert "| Lead time (days) | 7 | 15 | 25 |" in reply2


def test_link_grid_and_prose_divs_do_not_turn_into_div_tables() -> None:
    def link_row(y: float, items: tuple[tuple[str, str], ...]) -> Node:
        return Node(
            "div",
            rect=Rect(100, y, 600, 32),
            children=tuple(
                Node(
                    "div",
                    rect=Rect(100 + i * 180, y, 160, 32),
                    children=(
                        Node(
                            "a",
                            attrs={"href": href},
                            rect=Rect(100 + i * 180, y, 160, 32),
                            children=(Node("#text", text=label),),
                        ),
                    ),
                )
                for i, (label, href) in enumerate(items)
            ),
        )

    grid = Node(
        "div",
        rect=Rect(100, 200, 600, 72),
        children=(
            link_row(200, (("Item 1", "/1"), ("Item 2", "/2"), ("Item 3", "/3"))),
            link_row(236, (("Item 4", "/4"), ("Item 5", "/5"), ("Item 6", "/6"))),
        ),
    )
    reply = read(el("main", el("h1", "Catalogue"), grid))
    assert "| --- |" not in reply


def test_anonymous_numeric_divs_without_drawn_columns_do_not_make_a_table() -> None:
    def group(*values: str) -> Node:
        return Node(
            "div", children=tuple(Node("div", children=(Node("#text", text=v),)) for v in values)
        )

    stacked = Node(
        "div",
        children=(group("First stop", "Gate 8", "7 PM"), group("Next stop", "Gate 7", "9 AM")),
    )
    assert normalize_div_table(stacked) is stacked


def part(index: int, *cells: tuple[int, str], role: str = "gridcell") -> Node:
    """One half of a grid's row: its cells with the column numbers they carry."""
    return el(
        "div",
        *(el("div", text, role=role, **{"aria-colindex": str(at)}) for at, text in cells),
        role="row",
        **{"aria-rowindex": str(index)},
    )


def frozen(*, last: tuple[int, str] = (3, "8")) -> Node:
    """A grid whose first column stays in place: its names in one list, its values in another."""
    return el(
        "div",
        el(
            "div",
            el(
                "div",
                el(
                    "div",
                    el("input", type="checkbox"),
                    "Harbour",
                    role="columnheader",
                    **{"aria-colindex": "1"},
                ),
                role="row",
                **{"aria-rowindex": "1"},
            ),
            role="rowgroup",
        ),
        el("div", part(1, (2, "May"), (3, "June"), role="columnheader"), role="rowgroup"),
        el("div", part(2, (1, "North quay")), part(3, (1, "South quay")), role="rowgroup"),
        el("div", part(2, (2, "5"), (3, "6")), part(3, (2, "7"), last), role="rowgroup"),
        role="grid",
    )


def joined(grid: Node) -> str:
    page = join_split_rows(PageSnapshot(URL, URL, el("body", grid), 200))
    return from_snapshot(page, ScrapeOptions()).markdown.replace(" ", "")


def test_the_halves_of_a_grid_with_a_frozen_column_are_one_table() -> None:
    markdown = joined(frozen())
    assert "|Harbour|May|June|" in markdown
    assert "|Northquay|5|6|" in markdown
    assert "|Southquay|7|8|" in markdown
    assert "[]" not in markdown  # The box that selects the first column.


def test_a_whole_grid_is_left_as_it_was_captured() -> None:
    whole = el("div", part(1, (1, "Harbour"), role="columnheader"), part(2, (1, "North quay")))
    page = PageSnapshot(URL, URL, el("body", replace(whole, attrs={"role": "grid"})), 200)
    assert join_split_rows(page) is page


def test_the_halves_stay_apart_when_their_numbers_do_not_fit() -> None:
    # Two values for one place, and a row whose last value was not drawn.
    for last in ((2, "8"), (4, "8")):
        assert "Southquay|7" not in joined(frozen(last=last))
