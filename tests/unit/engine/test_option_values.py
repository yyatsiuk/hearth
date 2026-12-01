"""Option-value groups (variant buttons and swatches) and empty-heading pruning."""

from datetime import UTC, datetime

from hearth.engine.direct import RawResource
from hearth.engine.documents import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions


def read(html: str, mode: Mode = "main") -> Document:
    url = "https://example.org/item"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode))


def test_button_and_swatch_option_groups_emit_one_line_each() -> None:
    doc = read("""
        <main><h1>Vacuum Bottle</h1>
        <p>Double-wall stainless steel insulated bottle.</p>
        <div>
          <h3>Color</h3>
          <div>
            <span><img src="/blk.png" alt="Black"></span>
            <span><img src="/wht.png" title="White"></span>
            <button aria-label="Select Pink"></button>
          </div>
        </div>
        <div>
          <h3>Capacity</h3>
          <div>
            <button>350ml</button>
            <button>500ml</button>
            <button>750ml</button>
          </div>
        </div>
        <div>
          <p>Finish: Matte</p>
          <div>
            <button>Glossy</button>
            <button>Brushed</button>
          </div>
        </div>
        </main>""")
    assert "Color: Black, White, Pink" in doc.markdown
    assert "Capacity: 350ml, 500ml, 750ml" in doc.markdown
    assert "Finish: Matte, Glossy, Brushed" in doc.markdown


def test_explicit_labelled_radiogroup_of_buttons_emits_one_line_while_anonymous_stays_out() -> None:
    doc = read("""
        <main><h1>Vacuum Bottle</h1>
        <p>Insulated bottle details and overview.</p>
        <div role="radiogroup" aria-label="Lid style">
          <button>Flip</button>
          <button>Straw</button>
          <button>Screw</button>
        </div>
        <div role="radiogroup">
          <button>System theme</button>
          <button>Light theme</button>
          <button>Dark theme</button>
        </div>
        </main>""")
    assert "Lid style: Flip, Straw, Screw" in doc.markdown
    assert "System theme" not in doc.markdown


def test_single_permalink_bookmark_links_and_action_buttons_are_not_option_groups() -> None:
    doc = read("""
        <main><h1>Vacuum Bottle</h1>
        <div>
          <h2>Introduction</h2>
          <a href="#intro" aria-label="Permalink for this section"></a>
        </div>
        <p>Stainless steel body with vacuum seal.</p>
        <div>
          <p>Bookmark:</p>
          <div>
            <a href="https://example.net/a" title="Bookmark on Site A">
              <img src="/a.png" alt="Site A"></a>
            <a href="https://example.net/b" title="Bookmark on Site B">
              <img src="/b.png" alt="Site B"></a>
          </div>
        </div>
        <div>
          <h3>Actions</h3>
          <div>
            <button>Add to cart</button>
            <button>Buy now</button>
          </div>
        </div>
        </main>""")
    assert "## Introduction" in doc.markdown
    assert "Permalink for this section" not in doc.markdown
    assert "Bookmark on Site A" not in doc.markdown
    assert "Add to cart" not in doc.markdown


def test_empty_headings_are_dropped_while_list_item_headings_and_kickers_stay() -> None:
    doc = read("""
        <main>
        <h3>Hardware</h3>
        <h1>Vacuum Bottle</h1>
        <p>Stainless steel bottle.</p>
        <h2>Color</h2>
        <h2>Capacity</h2>
        <h3></h3>
        <h2>Specifications</h2>
        <ul>
          <li><h4>material stainless steel</h4></li>
          <li><h4>capacity 500ml</h4></li>
        </ul>
        <h2>Lead time</h2>
        <h2>Shipping</h2>
        <p>Ships in 7 days.</p>
        <h2>Variations</h2>
        </main>""")
    assert "### Hardware" in doc.markdown
    assert "# Vacuum Bottle" in doc.markdown
    assert "## Specifications" in doc.markdown
    assert "#### material stainless steel" in doc.markdown
    assert "## Shipping" in doc.markdown
    assert "Ships in 7 days." in doc.markdown
    for empty in ("## Color", "## Capacity", "## Lead time", "## Variations"):
        assert empty not in doc.markdown
    assert "\n###\n" not in doc.markdown
