"""Repeated multi-part blocks (such as sticky side-panel copies) emit once, keeping the fuller."""

from datetime import UTC, datetime

import pytest

from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import from_snapshot
from hearth.engine.http_first.extract import layout_free_snapshot
from hearth.models import Document, Mode, ScrapeOptions


def read(html: str, mode: Mode = "main") -> Document:
    url = "https://example.org/item"
    snapshot = layout_free_snapshot(
        RawResource(url, url, 200, {}, html.encode(), datetime.now(UTC))
    )
    return from_snapshot(snapshot, ScrapeOptions(mode=mode))


def test_duplicate_price_tiers_shipping_and_order_protection_emit_once_keeping_fuller() -> None:
    doc = read("""
        <main>
          <script type="application/ld+json">{"@type":"Product","name":"500ml Insulated Bottle",
          "offers":{"@type":"Offer","price":"4.99","priceCurrency":"USD"}}</script>
          <div class="primary">
            <h1>500ml Insulated Bottle</h1>
            <div class="tiers">
              <div><strong>$4.99</strong></div>
              <div>500-9,999 pieces</div>
              <div><strong>$2.99</strong></div>
              <div>&ge;10,000 pieces</div>
            </div>
            <div class="shipping">
              <p><strong>Shipping</strong></p>
              <p>Ocean freight via carrier</p>
              <p>Shipping fee: Starts at US$0.84/kg with a 50kg minimum.</p>
              <p>Transit time: Est. 17-24 days</p>
            </div>
            <section class="protection-short">
              <h3>Order protection</h3>
              <h4>Secure payments</h4>
              <h4>Easy Return</h4>
              <h4>Money-back protection</h4>
              <p>Only orders placed and paid on this marketplace qualify.</p>
            </section>
          </div>
          <div class="side-panel">
            <div class="tiers">
              <div><strong>$4.99</strong></div>
              <div>500-9,999 pieces</div>
              <div><strong>$2.99</strong></div>
              <div>&ge;10,000 pieces</div>
            </div>
            <div class="shipping">
              <p><strong>Shipping</strong></p>
              <p>Ocean freight via carrier</p>
              <p>Shipping fee: Starts at US$0.84/kg with a 50kg minimum.</p>
              <p>Transit time: Est. 17-24 days</p>
            </div>
            <section class="protection-full">
              <h3>Order protection</h3>
              <h4>Secure payments</h4>
              <p>Every payment is secured with strict encryption protocols.</p>
              <h4>Easy Return</h4>
              <p>Make free local returns for defects on qualifying purchases.</p>
              <h4>Money-back protection</h4>
              <p>Claim a refund if your order fails to ship or arrives damaged.</p>
              <p>Only orders placed and paid on this marketplace qualify.</p>
            </section>
          </div>
        </main>""")
    md = doc.markdown
    assert md.count("500-9,999 pieces") == 1
    assert md.count("Ocean freight via carrier") == 1
    assert md.count("### Order protection") == 1
    # Fuller copy wins even when it appears second.
    assert "Every payment is secured with strict encryption protocols." in md
    assert "Claim a refund if your order fails to ship or arrives damaged." in md


def test_short_blocks_single_notes_code_and_peer_list_items_do_not_collapse() -> None:
    doc = read("""
        <main>
          <h1>Guide</h1>
          <section class="a">
            <h2>Small</h2>
            <div><p>Note</p><p>Keep dry.</p><p>Store cool.</p></div>
            <div><p>This single paragraph warning is repeated verbatim in two places.</p></div>
          </section>
          <section class="b">
            <h2>Large</h2>
            <div><p>Note</p><p>Keep dry.</p><p>Store cool.</p></div>
            <div><p>This single paragraph warning is repeated verbatim in two places.</p></div>
          </section>
          <section class="reviews">
            <article>
              <div><div>5 out of 5 stars</div><div>5 out of 5 stars review</div>
                   <div>Verified Purchase</div></div>
              <h3>Great bottle</h3>
              <p>Keeps cold water icy for a full day on the trail without leaking.</p>
            </article>
            <article>
              <div><div>5 out of 5 stars</div><div>5 out of 5 stars review</div>
                   <div>Verified Purchase</div></div>
              <h3>Solid lid</h3>
              <p>Threads seal tightly in a backpack and fit standard cup holders.</p>
            </article>
            <article>
              <div><div>5 out of 5 stars</div><div>5 out of 5 stars review</div>
                   <div>Verified Purchase</div></div>
              <h3>Nice finish</h3>
              <p>Powder coat resists scratches even after months of daily commute.</p>
            </article>
          </section>
        </main>""")
    md = doc.markdown
    assert md.count("Keep dry.") == 2
    assert md.count("This single paragraph warning is repeated verbatim in two places.") == 2
    assert md.count("Verified Purchase") == 3


def test_shared_paragraphs_with_different_links_keep_both_destinations() -> None:
    def panel(path: str) -> str:
        return (
            f"<section><h2>{path}</h2><div><p>Delivery terms</p><p>Choose a carrier</p>"
            f"<p><a href='{path}'>Read the full delivery terms</a></p></div></section>"
        )

    doc = read("<main><h1>Delivery guide</h1>" + panel("/rail") + panel("/sea") + "</main>")
    assert "https://example.org/rail" in doc.markdown
    assert "https://example.org/sea" in doc.markdown


def test_two_variants_keep_their_identical_prices_in_their_own_sections() -> None:
    offers = (
        "<div><p>$39.95</p><p>One to ten pieces</p><p>$29.95</p><p>More than ten pieces</p></div>"
    )
    doc = read(
        "<main><h1>Sample bottle</h1><p>$39.95</p>"
        f"<section><h2>Small</h2>{offers}</section>"
        f"<section><h2>Large</h2>{offers}</section></main>"
    )
    assert doc.markdown.count("More than ten pieces") == 2


@pytest.mark.parametrize("sticky_first", [False, True])
def test_only_a_matching_sticky_purchase_summary_is_dropped(sticky_first: bool) -> None:
    tiers = "<div><p>$40.00</p><p>Five pieces</p><p>$30.00</p><p>Twenty pieces</p></div>"
    field = "<p>Finish: glazed</p>"

    def markup(extra: str) -> str:
        main = f"<div><h1>Clay pot</h1><p>$40.00</p>{tiers}{field}<p>Dishwasher safe.</p></div>"
        side = (
            f'<div style="position:sticky">{tiers}<a href="#">Edit selections</a>'
            f"{field}{extra}</div>"
        )
        return "<main>" + (side + main if sticky_first else main + side) + "</main>"

    doc = read(markup(""))
    assert doc.markdown.count("Finish: glazed") == 1
    assert "Edit selections" not in doc.markdown
    assert "Collection is free" in read(markup("<p>Collection is free</p>")).markdown
