"""Repeated two-part label/value rows emit as `- Label: value` lines."""

from datetime import UTC, datetime

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect
from hearth.models import Document, Mode, ScrapeOptions


def read(html: str, mode: Mode = "main") -> Document:
    url = "https://example.org/spec"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode))


def test_two_part_div_rows_and_four_cell_two_pair_rows_emit_bullet_pairs() -> None:
    doc = read("""
        <main><h1>Vacuum Bottle</h1>
        <h2>Key attributes</h2>
        <div class="attrs">
          <div style="display:flex"><div class="term">Model Number</div><div>HJT-001</div></div>
          <div style="display:flex"><div class="term">Place of Origin</div>
            <div>Zhejiang, China</div></div>
          <div style="display:flex"><div class="term">Material:</div>
            <div><a href="/steel">304 Stainless Steel</a></div></div>
        </div>
        <h2>Dimensions</h2>
        <div class="grid">
          <div style="display:grid">
            <div class="term">Capacity</div><div>500ml</div>
            <div class="term">Weight</div><div>320g</div>
          </div>
          <div style="display:grid">
            <div class="term">Height</div><div>22 cm</div>
            <div class="term">Diameter</div><div>7 cm</div>
          </div>
        </div>
        </main>""")
    assert "- Model Number: HJT-001" in doc.markdown
    assert "- Place of Origin: Zhejiang, China" in doc.markdown
    assert "- Material: [304 Stainless Steel](https://example.org/steel)" in doc.markdown
    assert "- Capacity: 500ml" in doc.markdown
    assert "- Weight: 320g" in doc.markdown
    assert "- Height: 22 cm" in doc.markdown
    assert "- Diameter: 7 cm" in doc.markdown


def test_dl_and_geometry_aligned_two_column_grid_emit_bullet_pairs() -> None:
    dl_doc = read("""
        <main><h1>Pump</h1>
        <dl>
          <dt>Flow rate</dt><dd>12 L/min</dd>
          <dt>Voltage</dt><dd>24 V DC</dd>
        </dl>
        </main>""")
    assert "- Flow rate: 12 L/min" in dl_doc.markdown
    assert "- Voltage: 24 V DC" in dl_doc.markdown

    def cell(text: str, x: float, y: float) -> Node:
        box = Rect(x, y, 200, 28)
        return Node("div", rect=box, children=(Node("#text", text=text, rect=box),))

    grid = Node(
        "div",
        rect=Rect(0, 100, 500, 90),
        children=(
            cell("Selling units", 0, 100),
            cell("Single item", 220, 100),
            cell("Single package size", 0, 136),
            cell("24 x 8 x 8 cm", 220, 136),
        ),
    )
    # Horizontal anonymous cells also count when flex wraps them in explicit rows.
    flex_rows = Node(
        "section",
        rect=grid.rect,
        children=tuple(
            Node(
                "div",
                rect=grid.rect,
                styles={"display": "flex"},
                children=(cell(label, 0, y), cell(value, 220, y)),
            )
            for label, value, y in (("Height", "80 cm", 260), ("Width", "60 cm", 320))
        ),
    )
    body = Node(
        "body",
        rect=Rect(0, 0, 1000, 600),
        children=(
            Node(
                "main",
                rect=Rect(0, 0, 1000, 600),
                children=(
                    Node(
                        "h1",
                        rect=Rect(0, 0, 500, 40),
                        children=(Node("#text", text="Bottle", rect=Rect(0, 0, 500, 40)),),
                    ),
                    grid,
                    flex_rows,
                ),
            ),
        ),
    )
    snap = PageSnapshot("https://example.org/p", "https://example.org/p", body, 200)
    doc = from_snapshot(snap, ScrapeOptions(mode="main"))
    assert "- Selling units: Single item" in doc.markdown
    assert "- Single package size: 24 x 8 x 8 cm" in doc.markdown
    assert "- Height: 80 cm" in doc.markdown and "- Width: 60 cm" in doc.markdown


def test_non_attribute_pairs_and_existing_tables_stay_unchanged() -> None:
    doc = read("""
        <main><h1>Details</h1>
        <ul>
          <li><span>Mon</span> <span>8 AM to 8 PM</span></li>
          <li><span>Tue</span> <span>8 AM to 8 PM</span></li>
        </ul>
        <div class="pricing">
          <div><div>$10.00</div><div>1 - 99 pieces</div></div>
          <div><div>$8.50</div><div>100+ pieces</div></div>
        </div>
        <div class="reviews">
          <div><div>Reviewer name: Alice</div><div>Top Reviewer</div></div>
          <div><div>Item details: 500ml</div><div>Verified</div></div>
        </div>
        <table>
          <tr><th>Code</th><th>Meaning</th></tr>
          <tr><td>200</td><td>OK</td></tr>
          <tr><td>201</td><td>Created</td></tr>
        </table>
        </main>""")
    assert "- Mon 8 AM to 8 PM" in doc.markdown
    assert "- $10.00:" not in doc.markdown
    assert "Reviewer name: Alice: Top Reviewer" not in doc.markdown
    assert "| Code | Meaning |" in doc.markdown


def test_two_line_prose_and_inline_spacing_beside_attribute_rows() -> None:
    doc = read("""
        <main><h1>Journey</h1>
        <section>
        <div><p>By the river</p><p>I waited for a boat.</p></div>
        <div><p>At the crossing</p><p>The ferryman waved.</p></div>
        </section>
        <section>
        <div><div>Beyond the hill</div><div>my story continues</div></div>
        <div><div>Across the stream</div><div>a new chapter begins</div></div>
        </section>
        <section>
        <span>A</span> <span>B</span>
        <div style="display:flex"><div class="term">Width</div><div>2 m</div></div>
        <div style="display:flex"><div class="term">Length</div><div>6 m</div></div>
        </section></main>""")
    assert "By the river\n\nI waited" in doc.markdown
    assert "At the crossing\n\nThe ferryman" in doc.markdown
    assert "A B" in doc.markdown
    assert "Beyond the hill\n\nmy story continues" in doc.markdown
    assert "- Width: 2 m" in doc.markdown


def test_vertical_flex_and_single_column_grid_are_still_paragraphs() -> None:
    for layout in ("display:flex;flex-direction:column", "display:grid;grid-template-columns:1fr"):
        doc = read(f"""
            <main><h1>Field notes</h1>
              <div style="{layout}"><div>The rain had stopped</div><div>We walked home</div></div>
              <div style="{layout}"><div>The gate was open</div><div>We went inside</div></div>
            </main>""")
        assert "The rain had stopped\n\nWe walked home" in doc.markdown
        assert "The gate was open\n\nWe went inside" in doc.markdown
