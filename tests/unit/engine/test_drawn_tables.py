"""Claims about drawn tables are based on visible rows and trustworthy totals."""

from dataclasses import replace

from hearth.document_output import render_header
from hearth.engine.documents import from_snapshot
from hearth.engine.snapshot import Node, PageSnapshot, Rect
from hearth.models import ScrapeOptions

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
