"""A reply distinguishes body text from titles, image descriptions and missing values."""

import pytest

from hearth.models import Document
from hearth.output.document import render_document
from tests.support.shop_page import reading


def page(body: str) -> Document:
    return reading(f"<html><head><title>Departures</title></head><body>{body}</body></html>")


@pytest.mark.parametrize(
    "body",
    [
        "<nav>About this service and contact details</nav><main></main>",
        "<main><h1>Departures</h1></main>",
        "<main><p>Departures</p></main>",
        '<main><img width="400" height="300" alt="Menu" src="/menu.png">'
        '<img width="400" height="300" alt="Prices" src="/price.png"></main>',
        '<main><h1>Departures</h1><hr><a href="/full">'
        '<img width="400" height="300" alt="Full fare table" src="/fares.png"></a></main>',
        '<img width="600" height="100" src="/logo.png" alt="Our company logo">',
    ],
)
def test_only_a_title_or_image_caption_does_not_answer_a_text_query(body: str) -> None:
    doc = page(body)
    reply = render_document(doc, query="platform")
    assert doc.status == "error" and doc.block and doc.block.kind == "not_rendered"
    assert "text" in doc.block.evidence and doc.block.suggestion
    assert "Passages for" not in reply


def test_one_real_word_can_be_the_whole_answer() -> None:
    doc = page("<main><p>Cancelled</p></main>")
    assert doc.ok and doc.stats.words == 1 and doc.markdown == "Cancelled"


@pytest.mark.parametrize("tag", ["p", "pre", "code"])
def test_literal_caption_syntax_in_prose_or_code_is_body_text(tag: str) -> None:
    doc = page(f"<main><{tag}>[Image: Menu]</{tag}></main>")
    assert doc.ok and "Menu" in doc.markdown


@pytest.mark.parametrize(
    "body",
    [
        "<pre># Run the check</pre>",
        '<h1><a href="/schedule">Platform 3</a></h1>',
    ],
)
def test_a_code_sample_or_link_can_be_the_entire_reading(body: str) -> None:
    doc = page(f"<main>{body}</main>")
    assert doc.ok and doc.markdown


def test_named_images_are_reported_within_a_bound_even_in_query_replies() -> None:
    figures = "".join(
        f'<img width="440" height="120" src="/price/zone{i}.png" alt="Zone {i}">'
        for i in range(1, 16)
    )
    doc = page(f"<main><p>Check the printed values below.</p>{figures}</main>")
    reply = render_document(doc, query="rider")
    assert "15 images hold content" in reply
    assert "https://example-forum.com/price/zone1.png" in reply and "Zone 1" in reply
    assert "https://example-forum.com/price/zone15.png" not in reply
    assert "more" in reply and len(reply) < 3600


def test_several_large_unnamed_images_among_few_words_are_reported() -> None:
    figs = "".join(f'<img src="/img{i}.png" width="500" height="200">' for i in range(2))
    doc = page(f"<main><p>Platform diagrams below.</p>{figs}</main>")
    reply = render_document(doc)
    assert "2 images hold content" in reply and "no alt text" in reply


def test_a_small_menu_icon_and_a_named_image_in_navigation_are_silent() -> None:
    doc = page(
        '<nav><img src="/fare-table.png" width="600" height="200"></nav>'
        '<main><img src="/menu.svg" width="24" height="24"><p>Closed today.</p></main>'
    )
    assert "images hold content" not in render_document(doc)


def test_a_photo_of_people_at_a_table_is_not_a_table_of_data() -> None:
    doc = page(
        '<main><p>The visitor gallery.</p><img src="/table/archive/party.jpg" width="500" '
        'height="300" alt="Two people sitting at a table near a window."></main>'
    )
    assert doc.ok and not any(w.startswith("content_images:") for w in doc.diagnostics.warnings)


@pytest.mark.parametrize("amount", ["0", "9.80"])
def test_unfilled_range_fields_keep_the_other_values_and_name_the_next_step(amount: str) -> None:
    doc = page(
        f"<main><p>= {amount} USD</p><p>From</p><p>Invalid date</p>"
        "<p>To</p><p>Invalid date</p></main>"
    )
    reply = render_document(doc)
    assert "Status: INCOMPLETE" in reply and f"= {amount} USD" in reply
    assert "source data" in reply


@pytest.mark.parametrize(
    "fields",
    [
        "<p>Amount:</p><p>NaN</p>",
        "<p>Amount:</p><p>{{total}}</p>",
        "<p>From</p><p>2026-12-01</p><p>To</p><p>Invalid date</p>",
        "<p>From</p><p>Invalid date</p><p>To</p><p>2 December 2026</p>",
    ],
)
def test_one_unfilled_field_is_identified_when_its_label_is_clear(fields: str) -> None:
    assert "Status: INCOMPLETE" in render_document(page(f"<main>{fields}</main>"))


def test_a_real_zero_and_examples_of_invalid_dates_stay_readable() -> None:
    doc = page(
        "<main><p>Rate: 0</p><p>An invalid date means the parser rejected the value.</p>"
        "<pre>From\nInvalid date\nTo\nInvalid date</pre><pre>Amount:\nNaN</pre></main>"
    )
    assert doc.ok and "INCOMPLETE" not in render_document(doc)
