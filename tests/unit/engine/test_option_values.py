"""Option-value groups (variant buttons and swatches) and empty-heading pruning."""

from datetime import UTC, datetime

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions


def read(html: str, mode: Mode = "main", *, images: bool = False) -> Document:
    url = "https://example.org/item"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode, include_images=images))


def test_button_and_swatch_option_groups_emit_one_line_each() -> None:
    doc = read("""
        <main><h1>Vacuum Bottle</h1><p>$19.50</p>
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
        <h2><button aria-expanded="false" aria-controls="color">Color</button></h2>
        <div hidden id="color"></div>
        <h2><button aria-expanded="false" aria-controls="capacity">Capacity</button></h2>
        <div hidden id="capacity"></div>
        <h3></h3>
        <h2>Specifications</h2>
        <ul>
          <li><h4>material stainless steel</h4></li>
          <li><h4>capacity 500ml</h4></li>
        </ul>
        <h2><button aria-expanded="false" aria-controls="lead-time">Lead time</button></h2>
        <div hidden id="lead-time"></div>
        <h2>Shipping</h2>
        <p>Ships in 7 days.</p>
        <h2><button aria-expanded="false" aria-controls="variations">Variations</button></h2>
        <div hidden id="variations"></div>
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


def test_standalone_headings_in_a_sibling_block_can_be_the_content() -> None:
    doc = read("""
        <main><h1>Research guide</h1>
        <section><h2>Authors</h2></section>
        <div><h3>Alix</h3><h3>Pat</h3></div>
        <h2>Works</h2><p>Field methods.</p></main>""")
    assert "## Authors\n\n### Alix\n\n### Pat" in doc.markdown


def test_all_swatch_names_survive_and_hidden_swatch_stays_out() -> None:
    options = "".join(f"<button>Finish {n}</button>" for n in range(32))
    doc = read(f"""
        <main><h1>Materials</h1><p>$4.20</p>
        <fieldset><legend>Finish</legend>{options}</fieldset>
        <div><h3>Lid</h3><div>
          <button>Flat</button><button>Dome</button>
          <span hidden><img src="/x" alt="Preview only"></span>
        </div></div></main>""")
    assert "Finish 30, Finish 31" in doc.markdown
    assert "Lid: Flat, Dome" in doc.markdown
    assert "Preview only" not in doc.markdown


def test_direct_images_and_icon_buttons_keep_all_option_names() -> None:
    doc = read("""
        <main><h1>Textile</h1><p>$8.25</p><div><h3>Palette</h3>
        <div><img src="/s" alt="Sand"><button aria-label="Choose Blue"></button>
        <button title="Green"></button></div></div></main>""")
    assert "Palette: Sand, Blue, Green" in doc.markdown


def test_product_sections_retain_drawn_choices_and_name_the_empty_slots() -> None:
    doc = read("""
        <html><head><meta property="og:type" content="product">
        <meta property="og:title" content="Bottle"></head><body><main><h1>Bottle</h1>
        <section><h2>Color</h2><fieldset aria-label="Color">
          <button>Black</button><button>White</button></fieldset></section>
        <section><h2>Capacity</h2><div role="radiogroup" aria-label="Capacity">
          <button>500 ml</button></div></section>
        <section><h2>Lead time</h2><div></div></section>
        <section><h2>Variations</h2><p>Selected: <output></output></p></section>
        <section><div><h2>Packaging and delivery</h2></div><div></div></section>
        <div><p>One carton, shipped by sea.</p></div>
        </main></body></html>""")
    assert "Color: Black, White" in doc.markdown
    assert "Capacity: 500 ml" in doc.markdown
    assert "Lead time" not in doc.markdown and "Variations" not in doc.markdown
    assert "## Packaging and delivery\n\nOne carton, shipped by sea." in doc.markdown
    (notice,) = (w for w in doc.diagnostics.warnings if "no text" in w)
    assert "2 sections" in notice and "“Lead time”" in notice and "“Variations”" in notice


def test_article_gallery_remains_a_gallery_and_product_choices_keep_images() -> None:
    images = '<img alt="Front" src="/front.png"><img alt="Rear" src="/back.png">'
    article = read(f"<main><h1>Field guide</h1><h2>Field diagrams</h2>{images}</main>", images=True)
    assert (
        "## Field diagrams" in article.markdown and "Field diagrams: Front" not in article.markdown
    )
    product = read(
        f"<main><h1>Fabric</h1><p>$19.50</p><div><h2>Finish</h2>{images}</div></main>",
        images=True,
    )
    assert "Finish: Front, Rear" in product.markdown
    for reply in (article.markdown, product.markdown):
        assert "https://example.org/front.png" in reply and "https://example.org/back.png" in reply


def test_one_named_option_button_under_a_product_label_survives() -> None:
    doc = read("""
        <main><h1>Reeds</h1><p>$4.20</p>
        <div><h3>Size</h3><div><button>14 mm</button></div></div>
        <div><h3>Finish</h3><div role="button">Gloss</div></div>
        </main>""")
    assert "Size: 14 mm" in doc.markdown and "Finish: Gloss" in doc.markdown
