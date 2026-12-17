"""An image line that only repeats words the reader already has is left out."""

import re
import time
from dataclasses import replace

from hearth.engine.content import ContentNode
from hearth.engine.extract.twin_links import twin_links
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


# --- a numbered gallery of one product ----------------------------------------------------------


def gallery(*alts: str, size: tuple[int, int] = (60, 60)) -> list[Node]:
    return [n("li", "", thumb(alt, size)) for alt in alts]


def lines(output: str) -> list[str]:
    return re.findall(r"\[Image: [^\]]*\]", output)


def test_the_later_photos_of_a_numbered_gallery_are_left_out() -> None:
    alts = [f"Ridge Peak Tent Fly {i}" for i in range(4)]
    assert lines(md(n("ul", "", *gallery(*alts)))) == ["[Image: Ridge Peak Tent Fly 0]"]


def test_words_glued_in_the_title_do_not_hide_the_series() -> None:
    alts = [
        "Cedar RidgeIronwood 5 Tent 1",
        "Cedar Ridge Ironwood 5 Tent 2",
        "Cedar Ridge Ironwood 5 Tent 3",
    ]
    assert lines(md(n("ul", "", *gallery(*alts)))) == ["[Image: Cedar RidgeIronwood 5 Tent 1]"]


def test_the_number_may_stand_inside_the_title() -> None:
    alts = [f"Alt view image {i} of 7 - Titan graphics card" for i in (1, 2, 3, 4)]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 1


def test_two_numbered_photos_are_not_a_series() -> None:
    alts = ["Ridge Peak Tent Fly 1", "Ridge Peak Tent Fly 2"]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 2


def test_names_that_differ_in_more_than_a_number_stay() -> None:
    alts = ["Ridge Peak Tent Fly 1", "Ridge Peak Tent Door 2", "Ridge Peak Tent Pole 3"]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 3


def test_model_numbers_are_not_photo_numbers() -> None:
    alts = [f"Replacement parts for phone {i} Pro" for i in (16, 15, 14, 13)]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 4
    sizes = [f"Camp stove for {i} people with case" for i in (4, 6, 8)]
    assert len(lines(md(n("ul", "", *gallery(*sizes))))) == 3


def test_years_are_not_photo_numbers() -> None:
    alts = [f"Quarterly sales results in {year}" for year in (2022, 2023, 2024)]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 3


def test_large_numbered_pictures_in_a_manual_stay() -> None:
    steps = [f"Step {i} of the assembly" for i in (1, 2, 3)]
    figures = [thumb(alt, (640, 360)) for alt in steps]
    assert len(lines(md(*figures))) == 3
    plots = [n("figure", "", thumb(f"Figure {i}: Loss by epoch", (50, 50))) for i in (1, 2, 3)]
    assert len(lines(md(*plots))) == 3


def test_a_gallery_cut_by_a_long_text_is_two_galleries() -> None:
    text = n("p", " ".join(f"word{i}" for i in range(300)))
    first = gallery(*[f"Ridge Peak Tent Fly {i}" for i in range(3)])
    second = gallery(*[f"Ridge Peak Tent Door {i}" for i in range(3)])
    assert len(lines(md(n("ul", "", *first), text, n("ul", "", *second)))) == 2


# --- a picture link that goes where a title link goes -------------------------------------------


KETTLE = "Steel kettle 1.7 litre"


def tile(
    image_href: str,
    title: str,
    title_href: str,
    alt: str = KETTLE,
    size: tuple[int, int] = (120, 120),
) -> Node:
    return n(
        "div", "", n("a", "", thumb(alt, size), href=image_href), n("a", title, href=title_href)
    )


def test_a_photo_link_beside_a_title_link_to_the_same_address_loses_its_line() -> None:
    output = md(tile("/kettle?utm_source=feed#reviews", KETTLE, "/kettle"))
    assert "[Image:" not in output
    assert f"[{KETTLE}](https://example.com/kettle)" in output


def test_words_glued_in_the_title_link_still_count() -> None:
    output = md(tile("/kettle", "SteelKettle 1.7 litre", "/kettle"))
    assert "[Image:" not in output


def test_a_photo_link_to_another_address_keeps_its_line() -> None:
    assert f"[Image: {KETTLE}]" in md(tile("/kettle", KETTLE, "/kettle-2"))
    assert f"[Image: {KETTLE}]" in md(tile("/kettle?size=1", KETTLE, "/kettle?size=2"))


def test_a_title_link_that_names_nothing_leaves_the_photo_its_line() -> None:
    for words in ("Shop now", "Read more", "View", "$129.00", "From $129.00", "Add to cart"):
        assert f"[Image: {KETTLE}]" in md(tile("/kettle", words, "/kettle")), words


def test_a_description_with_words_the_title_lacks_keeps_its_line() -> None:
    alt = "Dr. Jane Doe, head of surgery, in the operating theatre"
    assert f"[Image: {alt}]" in md(tile("/team/jane", "Jane Doe", "/team/jane", alt))


def test_a_title_link_far_from_the_photo_leaves_the_photo_its_line() -> None:
    text = n("p", " ".join(f"word{i}" for i in range(300)))
    output = md(n("a", "", thumb(KETTLE), href="/kettle"), text, n("a", KETTLE, href="/kettle"))
    assert f"[Image: {KETTLE}]" in output


def test_a_logo_linked_to_the_home_page_keeps_its_line() -> None:
    logo = n("a", "", thumb("Kettle House steel and copper logo", (120, 40)), href="/")
    assert "[Image: Kettle House steel and copper logo]" in md(logo, n("a", "Home", href="/"))


def test_with_images_on_a_photo_link_beside_a_title_link_is_unchanged() -> None:
    output = md(tile("/kettle", KETTLE, "/kettle"), images=True)
    assert f"![{KETTLE}](https://example.com/kettle.jpg)" in output


# --- ratings and scores are not photo numbers; photo numbers count one by one ------------------


def test_star_ratings_are_not_photo_numbers() -> None:
    for numbers in ((1, 2, 3), (1, 3, 5), (1, 4, 5)):
        alts = [f"Rated {i} out of 5 stars" for i in numbers]
        assert len(lines(md(n("ul", "", *gallery(*alts))))) == 3, numbers
    scores = [f"Score {i} of 10 for taste" for i in (1, 2, 3)]
    assert len(lines(md(n("ul", "", *gallery(*scores))))) == 3
    fractions = [f"Quality {i}/5 on the test bench" for i in (1, 2, 3)]
    assert len(lines(md(n("ul", "", *gallery(*fractions))))) == 3
    stars = [f"{i} stars from our readers" for i in (1, 2, 3)]
    assert len(lines(md(n("ul", "", *gallery(*stars))))) == 3


def test_photo_numbers_that_skip_are_not_a_gallery() -> None:
    alts = [f"Ridge Peak Tent Fly {i}" for i in (1, 2, 4, 7)]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 4


def test_a_repeated_number_or_a_restart_stays_inside_a_gallery() -> None:
    alts = [f"Ridge Peak Tent Fly {i}" for i in (0, 1, 1, 2, 0, 1)]
    assert len(lines(md(n("ul", "", *gallery(*alts))))) == 1


def test_many_links_to_one_address_are_read_in_linear_time() -> None:
    def text(words: str) -> ContentNode:
        return ContentNode(tag="#text", text=words)

    def picture(k: int) -> ContentNode:
        attrs = {"alt": f"Ridge Tent colour number {k} view"}
        return ContentNode(tag="img", attrs=attrs)

    href = {"href": "https://example.com/p"}
    pairs = [
        child
        for k in range(20_000)
        for child in (
            ContentNode(tag="a", attrs=href, children=(picture(k),)),
            ContentNode(tag="a", attrs=href, children=(text(f"word{k} tent{k}"),)),
        )
    ]
    root = ContentNode(tag="div", children=tuple(pairs))
    start = time.perf_counter()
    assert len(twin_links(root, "https://example.com/list")) == 0
    # Quadratic in the links took 40 s for this; a window of 40 words takes well under 2.
    assert time.perf_counter() - start < 5
