"""Other-product card grids move after a product's own sections and cap to three cards."""

from datetime import UTC, datetime

import pytest

from hearth.caller import Surface, replying
from hearth.document_output import render_document
from hearth.engine.direct import RawResource
from hearth.engine.documents import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions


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
    assert doc.meta.get("omitted_product_cards") == "true"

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
    assert "omitted_product_cards" not in doc.meta


@pytest.mark.parametrize(
    ("surface", "tool", "expected", "forbidden"),
    [
        ("cli", "scrape", "read with --full to see all", 'mode="full"'),
        ("mcp", "scrape", 'read with mode="full" to see all', "--full"),
        ("cli", "batch_scrape", "use hearth scrape URL --full to see all", 'mode="full"'),
        ("mcp", "batch_scrape", 'use scrape(url, mode="full") to see all', "--full"),
    ],
)
def test_omitted_product_cards_line_follows_caller_surface(
    surface: Surface, tool: str, expected: str, forbidden: str
) -> None:
    cards = "".join(_card(i) for i in range(1, 6))
    doc = read(f"""
        <main>
          <h1>500ml Bottle</h1>
          <p>$3.20</p>
          <section><h2>Similar items</h2><ul>{cards}</ul></section>
          <section><h2>Details</h2><p>Food grade stainless steel body.</p></section>
        </main>""")
    with replying(surface, tool):
        rendered = render_document(doc)
    assert f"2 more product cards not shown ({expected})." in rendered
    assert forbidden not in rendered
