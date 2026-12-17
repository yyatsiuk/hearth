"""An image line that only repeats words the reader already has is left out."""

from dataclasses import replace

from hearth.engine.snapshot.page import Node, Rect
from tests.unit.engine.test_extraction import md, n

ALT = "Divers inspect the harbour bridge pylons at dawn"


def photo(alt: str = ALT) -> Node:
    return n("img", alt=alt, src="/photo.jpg")


def test_a_caption_that_repeats_the_alt_text_leaves_one_copy() -> None:
    output = md(n("figure", "", photo(), n("figcaption", f"{ALT}.")))
    assert output.count("harbour bridge pylons") == 1 and "[Image:" not in output


def test_the_same_description_twice_is_written_once() -> None:
    output = md(n("p", "Before the work."), photo(), n("p", "After the work."), photo())
    assert output.count(f"[Image: {ALT}]") == 1


def test_a_description_the_text_does_not_hold_stays() -> None:
    output = md(n("figure", "", photo(), n("figcaption", "Photo: city archive")))
    assert f"[Image: {ALT}]" in output and "city archive" in output


def test_text_far_from_the_image_does_not_count() -> None:
    filler = [n("p", f"Paragraph {i} " + "about the tender process " * 8) for i in range(6)]
    output = md(photo(), *filler, n("p", f"Later: {ALT}."))
    assert f"[Image: {ALT}]" in output


def test_a_linked_image_keeps_its_line_and_link() -> None:
    linked = n("a", "", photo(), href="/gallery/pylons")
    output = md(n("figure", "", linked, n("figcaption", ALT)))
    assert f"[[Image: {ALT}]](https://example.com/gallery/pylons)" in output


def test_with_images_on_the_picture_and_its_address_stay() -> None:
    output = md(n("figure", "", photo(), n("figcaption", ALT)), images=True)
    assert f"![{ALT}](https://example.com/photo.jpg)" in output


def test_link_to_the_picture_keeps_its_hover_caption() -> None:
    image = n("img", alt="Soundings", title="Depths recorded before the storm.", src="/map.png")
    for linked in (
        n("a", "", image, href="/map.png"),
        n("figure", "", n("a", "", image, href="/big.png")),
    ):
        for images in (False, True):
            output = md(linked, images=images)
            assert "Soundings" in output and "Depths recorded before the storm." in output


# --- a picture inside a link, card or list item that names itself ------------------------------

SHOT = "Stainless steel kettle with a wooden handle on a kitchen counter"


def thumb(alt: str = SHOT, size: tuple[int, int] = (120, 120)) -> Node:
    return replace(n("img", alt=alt, src="/kettle.jpg"), rect=Rect(0, 0, *size))


def test_a_picture_in_a_link_that_has_its_own_text_loses_its_line() -> None:
    card = n("a", "", thumb(), n("span", "Steel kettle 1.7 litre"), href="/kettle")
    output = md(card)
    assert "[Image:" not in output
    assert "[Steel kettle 1.7 litre](https://example.com/kettle)" in output


def test_a_linked_picture_whose_link_has_no_other_text_keeps_its_line() -> None:
    output = md(
        n("li", "", n("a", "", thumb(), href="/kettle"), n("span", "Steel kettle 1.7 litre"))
    )
    assert f"[[Image: {SHOT}]](https://example.com/kettle)" in output


def test_a_link_with_one_word_of_its_own_still_needs_its_picture() -> None:
    output = md(n("a", "", thumb(), n("span", "New"), href="/kettle"))
    assert f"[Image: {SHOT}]" in output


def test_a_picture_in_a_list_item_or_card_with_text_loses_its_line() -> None:
    item = n("li", "", thumb(), n("p", "Steel kettle 1.7 litre, ready to ship"))
    card = n(
        "div", "", thumb(), n("p", "Copper pan 24 cm, ready to ship"), **{"class": "product-card"}
    )
    assert "[Image:" not in md(n("ul", "", item), card)


def test_a_picture_in_a_list_item_without_other_text_keeps_its_line() -> None:
    assert f"[Image: {SHOT}]" in md(n("ul", "", n("li", "", thumb())))


def test_a_picture_in_a_figure_keeps_its_line_even_beside_other_text() -> None:
    figure = n("figure", "", thumb(size=(600, 300)), n("figcaption", "Kettle test, March 2025"))
    assert f"[Image: {SHOT}]" in md(figure)


def test_a_large_picture_standing_in_the_text_keeps_its_line() -> None:
    big = replace(n("img", alt=SHOT, src="/k.jpg"), rect=Rect(0, 0, 640, 360))
    assert f"[Image: {SHOT}]" in md(n("p", "The kettle is shown below. It heats fast."), big)


def test_a_photo_in_a_long_article_is_not_a_card() -> None:
    text = " ".join(f"sentence{i}" for i in range(400))
    output = md(n("article", "", n("p", text), thumb(size=(400, 250))))
    assert f"[Image: {SHOT}]" in output


def test_with_images_on_a_linked_picture_with_text_is_unchanged() -> None:
    card = n("a", "", thumb(), n("span", "Steel kettle 1.7 litre"), href="/kettle")
    assert f"![{SHOT}](https://example.com/kettle.jpg)" in md(card, images=True)


# --- a paragraph of description for a small, unlinked picture ----------------------------------

LONG = "A person in a green jacket pours hot water from a steel kettle into a white mug on a table"


def test_a_long_description_of_a_small_unlinked_picture_is_left_out() -> None:
    output = md(n("p", "Tea notes for the week."), thumb(LONG, (160, 90)), n("p", "More notes."))
    assert "[Image:" not in output and "Tea notes" in output


def test_a_long_description_stays_where_the_picture_is_large_linked_or_in_a_figure() -> None:
    large = replace(n("img", alt=LONG, src="/k.jpg"), rect=Rect(0, 0, 640, 360))
    linked = n("a", "", thumb(LONG, (160, 90)), href="/photo")
    figure = n("figure", "", thumb(LONG, (160, 90)), n("figcaption", "Kettle test"))
    for node in (large, linked, figure):
        assert f"[Image: {LONG}]" in md(n("p", "Tea notes for the week."), node)


def test_a_shorter_description_of_a_small_picture_stays() -> None:
    assert f"[Image: {SHOT}]" in md(n("p", "Tea notes for the week."), thumb())


def test_with_images_on_a_long_description_is_unchanged() -> None:
    output = md(thumb(LONG, (160, 90)), images=True)
    assert f"![{LONG}](https://example.com/kettle.jpg)" in output
