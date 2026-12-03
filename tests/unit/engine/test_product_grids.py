"""Other-product card grids move after a product's own sections and cap to three cards."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions
from hearth.output.document import render_document
from hearth.tools.caller import Surface, replying


def read(
    html: str, mode: Mode = "main", url: str = "https://example.org/item/bottle-500"
) -> Document:
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode))


def _card(i: int, *, path: str = "/item/other") -> str:
    return (
        f'<li><a href="{path}-{i}">Vacuum Tumbler Model {i}</a>'
        f"<span>${10 + i}.50</span><span>Min. order: 50 pieces</span></li>"
    )


def test_product_page_moves_other_product_grid_after_own_sections_and_caps_to_three() -> None:
    cards = "".join(_card(i) for i in range(1, 8))
    doc = read(f"""
        <main>
          <h1>500ml Insulated Stainless Steel Bottle</h1>
          <p>$3.20</p>
          <section>
            <h2>Other recommendations for your business</h2>
            <ul>{cards}</ul>
          </section>
          <section>
            <h2>Key attributes</h2>
            <div>
              <div><div>Material</div><div>304 Stainless Steel</div></div>
              <div><div>Model Number</div><div>HJT-001</div></div>
            </div>
          </section>
          <section>
            <h2>Packaging and delivery</h2>
            <p>Ships in individual Kraft boxes.</p>
          </section>
        </main>""")
    md = doc.markdown
    assert md.index("## Key attributes") < md.index("## Other recommendations for your business")
    assert md.index("## Packaging and delivery") < md.index(
        "## Other recommendations for your business"
    )
    for i in (1, 2, 3):
        assert f"Vacuum Tumbler Model {i}" in md
    for i in (4, 5, 6, 7):
        assert f"Vacuum Tumbler Model {i}" not in md
    assert "4 more product cards not shown" in md

    full = read(
        f"""
        <main>
          <h1>500ml Insulated Stainless Steel Bottle</h1>
          <p>$3.20</p>
          <section>
            <h2>Other recommendations for your business</h2>
            <ul>{cards}</ul>
          </section>
          <section>
            <h2>Key attributes</h2>
            <p>304 Stainless Steel</p>
          </section>
        </main>""",
        mode="full",
    )
    assert "Vacuum Tumbler Model 7" in full.markdown
    assert "more product cards not shown" not in full.markdown


def test_product_metadata_record_also_reorders_and_caps_grids() -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""
        <html><head><script type="application/ld+json">
        {{"@context":"https://schema.org","@type":"Product","name":"Steel Flask",
          "offers":{{"@type":"Offer","price":"14.99","priceCurrency":"USD"}}}}
        </script></head><body><main>
          <h1>Steel Flask</h1>
          <section><h2>Similar items</h2><ul>{cards}</ul></section>
          <section><h2>Specifications</h2><p>Double wall vacuum insulation.</p></section>
        </main></body></html>""")
    assert doc.markdown.index("## Specifications") < doc.markdown.index("## Similar items")
    assert "2 more product cards not shown" in doc.markdown


@pytest.mark.parametrize(
    ("title", "intro", "url"),
    [
        (
            "Insulated Bottles",
            "Showing 8 products in Drinkware.",
            "https://example.org/category/bottles",
        ),
        (
            "Search results for bottle",
            "8 results matching bottle.",
            "https://example.org/search?q=bottle",
        ),
        (
            "Acme Supplier Catalogue",
            "Browse all wholesale bottles from Acme.",
            "https://example.org/supplier/acme",
        ),
    ],
)
def test_listing_category_search_and_catalogue_pages_stay_unchanged(
    title: str, intro: str, url: str
) -> None:
    cards = "".join(_card(i) for i in range(1, 9))
    doc = read(
        f"""
        <main>
          <h1>{title}</h1>
          <p>{intro}</p>
          <ul>{cards}</ul>
        </main>""",
        url=url,
    )
    for i in range(1, 9):
        assert f"Vacuum Tumbler Model {i}" in doc.markdown
    assert "more product card" not in doc.markdown


@pytest.mark.parametrize("surface", ["mcp", "cli"])
def test_card_count_renders_on_both_surfaces(surface: Surface) -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""
        <main>
          <h1>500ml Bottle</h1>
          <p>$3.20</p>
          <section><h2>Similar items</h2><ul>{cards}</ul></section>
          <section><h2>Details</h2><p>Food grade stainless steel body.</p></section>
        </main>""")
    with replying(surface, "scrape"):
        rendered = render_document(doc)
    assert "2 more product cards not shown." in rendered


@pytest.mark.parametrize("page_type", ["CollectionPage", "SearchResultsPage", "ItemList"])
def test_page_declares_a_list_even_with_a_featured_price(page_type: str) -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""
        <script type="application/ld+json">{{"@type":"{page_type}"}}</script>
        <main><h1>Spring catalogue</h1><p>$3.20</p>
        <section><h2>Featured stock</h2><ul>{cards}</ul></section>
        <h2>About this collection</h2><p>Available while supplies last.</p></main>""")
    assert "Vacuum Tumbler Model 5" in doc.markdown


def test_unrelated_price_on_catalogue_does_not_make_it_a_product_page() -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""<main><h1>Browse our collection</h1>
        <section><h2>Membership fee</h2><p>$5.00</p></section>
        <section><h2>All items</h2><ul>{cards}</ul></section></main>""")
    assert "Vacuum Tumbler Model 5" in doc.markdown


def test_unlinked_priced_options_are_product_content() -> None:
    options = "".join(
        f"<li>Custom engraving upgrade with pattern {i} for ${i} per order</li>"
        for i in range(1, 6)
    )
    doc = read(f"""<main><h1>Travel cup</h1><p>$20.00</p>
        <section><h2>Options</h2><ul>{options}</ul></section></main>""")
    assert "pattern 5" in doc.markdown


def test_cap_preserves_non_card_siblings_and_does_not_move_product_details() -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""<main><h1>Travel cup</h1><p>$20.00</p>
        <div><div><h2>Other items</h2></div>
        <div>{cards}<p>Full comparison available from the seller</p></div>
        <div><h2>Guarantee</h2><p>Five years</p></div></div>
        <h2>Measurements</h2><p>500 ml</p></main>""")
    assert "Full comparison available from the seller" in doc.markdown
    assert doc.markdown.index("## Guarantee") < doc.markdown.index("## Other items")
    assert "2 more product cards not shown" in doc.markdown


def test_one_heading_for_several_slides_is_capped_once_across_the_deck() -> None:
    def tile(i: int) -> str:
        return f'<div role="link" data-href="/item/flask-{i}">Camping flask {i}<p>${i}</p></div>'

    slides = "".join(
        "<div>" + "".join(tile(i) for i in batch) + "</div>" for batch in ((1, 2), (3, 4), (5,))
    )
    doc = read(f"""<main><h1>Camp lantern</h1><p>$12</p>
        <section><h2>Matching equipment</h2><div>{slides}</div></section>
        <section><h2>Dimensions</h2><p>30 cm high</p></section></main>""")
    assert doc.markdown.index("## Dimensions") < doc.markdown.index("## Matching equipment")
    assert "Camping flask 3" in doc.markdown
    assert "Camping flask 4" not in doc.markdown
    assert doc.markdown.count("2 more product cards not shown") == 1


def test_mixed_heading_and_prose_keep_their_original_context() -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""<main><h1>Camp lantern</h1><p>$12</p>
        <div><h2>Care guide</h2><p>Hand wash the glass.</p></div>
        <ul>{cards}</ul><h2>Specifications</h2><p>Runs for 48 hours.</p></main>""")
    assert doc.markdown.index("Hand wash the glass.") < doc.markdown.index("## Specifications")
    assert "Vacuum Tumbler Model 5" in doc.markdown


@pytest.mark.parametrize(
    "destination", ["https://carrier{n}.example/rates", "/delivery/carrier-{n}"]
)
def test_priced_carriers_keep_all_shipping_options_beside_capped_products(destination: str) -> None:
    carriers = "".join(
        f'<li><a href="{destination.format(n=i)}">Freight service {i}</a><span>${i}.50</span></li>'
        for i in range(1, 6)
    )
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""<main><h1>Travel cup</h1><p>$20.00</p>
        <section><h2>Similar cups</h2><ul>{cards}</ul></section>
        <section><h2>Shipping options</h2><ul>{carriers}</ul></section></main>""")
    for i in range(1, 6):
        assert f"Freight service {i}" in doc.markdown
    assert doc.markdown.index("Freight service 5") < doc.markdown.index("## Similar cups")
    assert doc.markdown.count("2 more product cards not shown") == 1
    assert "Vacuum Tumbler Model 4" not in doc.markdown


def test_unmarked_catalogue_with_adjacent_amount_and_only_one_grid_stays_whole() -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""<main><h1>Clearance selection</h1><p>$20.00</p>
        <section><h2>Available items</h2><ul>{cards}</ul></section></main>""")
    assert "Vacuum Tumbler Model 5" in doc.markdown
    assert "more product cards not shown" not in doc.markdown


@pytest.mark.parametrize("title,cap", [("Other recommendations", True), ("Custom finishes", False)])
def test_unlinked_pictured_products_in_wrapped_slides(title: str, cap: bool) -> None:
    def tile(i: int) -> str:
        return f'<div><img alt="Flask {i}" src="/f{i}.png"><p>Flask {i}</p><p>${i}.20</p></div>'

    slides = "".join(
        '<div role="group"><div>' + "".join(tile(i) for i in batch) + "</div></div>"
        for batch in ((1, 2, 3), (4, 5), (6,))
    )
    doc = read(
        f"<main><h1>Camp lantern</h1><p>$12</p><section><h2>{title}</h2>{slides}"
        "</section><h2>Warranty</h2><p>Two years.</p></main>"
    )
    assert ("Flask 4" not in doc.markdown) == cap
    if cap:
        assert doc.markdown.index("Two years") < doc.markdown.index("Flask 1")
        assert doc.markdown.endswith("3 more product cards not shown.")


def test_product_heading_above_collapsed_table_reads_only_its_static_cells() -> None:
    doc = read("""
        <main><h1>Jug</h1><p>$20</p><div><h2>Dispatch time</h2><div style="display:none">
        <div><table><tr><td>Units</td><td>2-10</td></tr>
        <tr><td>Days</td><td>12<span hidden>999</span></td></tr>
        </table></div></div></div><h2>Notes</h2><p>Made to order.</p></main>""")
    assert "## Dispatch time" in doc.markdown and "| Days | 12 |" in doc.markdown


def test_single_pressed_option_beside_a_plain_caption() -> None:
    doc = read("""
        <main><h1>Jug</h1><p>$20</p><div><div><span>Capacity</span></div>
        <div><button aria-pressed="true" aria-label="17 oz">17 oz</button></div></div>
        <h2>Details</h2><p>Vacuum insulated.</p></main>""")
    assert "Capacity: 17 oz" in doc.markdown


def test_matched_seller_card_and_duplicate_attribute_preview() -> None:
    rows = (
        "<div><span title='Alloy'>Alloy</span><span title='Steel'>Steel</span></div>"
        "<div><span title='Lid'>Lid</span><span title='Cork'>Cork</span></div>"
    )
    doc = read(f"""<main><section><a href="/maker">Example Works</a>
        <a href="/history">Supplier profile</a><p>Open since 1982</p></section>
        <h1>Jug</h1><p>$20</p><div><h3>Attributes</h3>{rows}</div>
        <section><h2>Attributes</h2>{rows}<div><span title="Volume">Volume</span>
        <span title="2 L">2 L</span></div></section><h2>Reviews</h2><p>Sturdy.</p>
        <div><h3>About the supplier</h3><a href="/maker">Example Works</a></div></main>""")
    assert doc.markdown.count("Attributes") == 1
    assert (
        doc.markdown.index("# Jug")
        < doc.markdown.index("Sturdy.")
        < doc.markdown.index("Open since 1982")
    )


def test_tab_with_visible_named_section_is_loaded_but_missing_tab_is_named() -> None:
    doc = read("""
        <main><h1>Jug</h1><p>$20</p><div><div role="tablist">
        <button role="tab" aria-selected="false" aria-controls="tabs-content-care">Care</button>
        <button role="tab" aria-selected="false" aria-controls="tabs-content-sizes">Sizes</button>
        </div></div><section data-section="care"><h2>Care instructions</h2><p>Hand wash.</p>
        </section><section data-section="sizes"><h2>Sizes</h2><h3>Sizes in inches</h3></section>
        </main>""")
    notice = next(w for w in doc.diagnostics.warnings if w.startswith("incomplete:"))
    assert "Sizes" in notice and "Care" not in notice


@pytest.mark.parametrize("role", ["", 'role="radio"'])
def test_one_pictured_card_per_slide_preserves_variants(role: str) -> None:
    slides = "".join(
        f'<div role="group"><div {role}><img src="/{i}.jpg" alt="Finish {i}">'
        f"<p>Finish {i}</p><p>${i}.50</p></div></div>"
        for i in range(1, 6)
    )
    doc = read(
        f"<main><h1>Jug</h1><p>$20</p><h2>Recommendations</h2><div>{slides}</div>"
        "<h2>Specifications</h2><p>Double walled</p></main>"
    )
    assert ("Finish 5" in doc.markdown) == bool(role)
    assert ("2 more product cards" in doc.markdown) == (not role)
