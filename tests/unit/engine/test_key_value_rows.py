"""Repeated two-part label/value rows emit as `- Label: value` lines."""

from datetime import UTC, datetime

from hearth.engine.direct import RawResource
from hearth.engine.documents import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.engine.snapshot import Node, PageSnapshot, Rect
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
          <div><div>Model Number</div><div>HJT-001</div></div>
          <div><div>Place of Origin</div><div>Zhejiang, China</div></div>
          <div><div>Material:</div><div><a href="/steel">304 Stainless Steel</a></div></div>
        </div>
        <h2>Dimensions</h2>
        <div class="grid">
          <div>
            <div>Capacity</div><div>500ml</div>
            <div>Weight</div><div>320g</div>
          </div>
          <div>
            <div>Height</div><div>22 cm</div>
            <div>Diameter</div><div>7 cm</div>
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
                ),
            ),
        ),
    )
    snap = PageSnapshot("https://example.org/p", "https://example.org/p", body, 200)
    doc = from_snapshot(snap, ScrapeOptions(mode="main"))
    assert "- Selling units: Single item" in doc.markdown
    assert "- Single package size: 24 x 8 x 8 cm" in doc.markdown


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
