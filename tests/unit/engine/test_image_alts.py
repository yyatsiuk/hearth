"""An image line that only repeats words the reader already has is left out."""

from hearth.engine.snapshot.model import Node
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
