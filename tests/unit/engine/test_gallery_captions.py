from dataclasses import replace

from hearth.engine.extract.gallery_captions import prune_gallery_captions
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, Rect, walk
from tests.unit.engine.test_extraction import md, n

_CAPTION = "Two hikers reach the ridge above the village."
_PREVIEW = "Two hikers reach the ridge"
_CREDIT = "Photo: Lee"
_ALT = f"{_CAPTION} {_CREDIT} / Licensed for reuse."


def marked(tag: str, name: str, text: str = "", *children: Node) -> Node:
    return n(tag, text, *children, **{"class": name})


def image(alt: str, src: str = "https://example.org/ridge.jpg") -> Node:
    return n("img", alt=alt, src=src)


def caption(*extra: Node) -> Node:
    return marked(
        "div",
        "caption",
        "",
        marked("div", "caption-full", _CAPTION, marked("a", "more-caption", " less")),
        marked("div", "caption-truncated", _PREVIEW, marked("a", "more-caption", " ... more")),
        marked("span", "credit", _CREDIT),
        *extra,
    )


def test_gallery_collapses_slide_and_panel_copies_into_the_complete_image_description() -> None:
    photo = image(_ALT)
    slide = n("li", "", photo, caption())
    panel = marked("div", "control-panel", "", caption(), marked("span", "credit", _CREDIT))
    source = marked("div", "photo-gallery", "", slide, panel, n("p", "Independent gallery note."))

    result, count = prune_gallery_captions(source)

    assert count == 7
    assert text_content(result) == "Independent gallery note."
    assert [node for node in walk(result) if node.tag == "img"] == [photo]
    assert _CAPTION in text_content(source)
    assert prune_gallery_captions(result) == (result, 0)


def test_each_photo_keeps_its_caption_links_and_credits() -> None:
    link = n("a", "trail map", href="/map")
    first = n("li", "", image(_ALT), caption())
    other_photo = image("The valley at dusk.", "/valley.jpg")
    second = n(
        "li",
        "",
        other_photo,
        marked("div", "caption-full", _CAPTION, link),
        marked("span", "credit", _CREDIT),
    )
    unique_credit = marked("span", "credit", "Retouching by Casey")
    linked_copy = marked("div", "caption-full", "", n("a", _CAPTION, href="/license"))
    panel = marked("div", "control-panel", "", caption(), unique_credit, linked_copy)

    result, _ = prune_gallery_captions(marked("div", "gallery", "", first, second, panel))

    nodes = list(walk(result))
    assert (
        other_photo in nodes and link in nodes and unique_credit in nodes and linked_copy in nodes
    )
    assert text_content(result).count(_CREDIT) == 1


def test_no_cleanup_without_a_gallery_or_an_image_that_can_carry_the_caption() -> None:
    for photo in (
        image("A different scene in winter."),
        image(_ALT, ""),
        replace(image(_ALT), rect=Rect(0, 0, 1, 1)),
    ):
        slide = n("figure", "", photo, caption())
        gallery = marked("section", "gallery", "", slide)
        assert prune_gallery_captions(gallery) == (gallery, 0)

    outside = n("article", "", n("figure", "", image(_ALT), caption()))
    assert prune_gallery_captions(outside) == (outside, 0)


def test_a_link_on_the_credit_itself_keeps_its_destination() -> None:
    link = n("a", _CREDIT, href="/artist", **{"class": "credit"})
    gallery = marked("section", "gallery", "", n("figure", "", image(_ALT), link))
    assert prune_gallery_captions(gallery) == (gallery, 0)


def test_a_nested_gallery_cannot_supply_the_outer_panels_missing_image() -> None:
    nested = marked("div", "gallery", "", n("figure", "", image(_ALT)))
    outer = marked("div", "gallery", "", nested, marked("div", "control-panel", "", caption()))
    assert prune_gallery_captions(outer) == (outer, 0)


def test_rendered_gallery_keeps_links_wrapping_or_inside_a_caption_and_credit() -> None:
    linked_credit = n("a", "", marked("span", "credit", _CREDIT), href="/license")
    linked_caption = marked("div", "caption-full", "", n("a", _CAPTION, href="/ridge"))
    slide = n("figure", "", image(_ALT), linked_credit, linked_caption)
    markdown = md(marked("div", "gallery", "", slide))
    assert f"[{_CREDIT}](https://example.com/license)" in markdown
    assert f"[{_CAPTION}](https://example.com/ridge)" in markdown


def test_a_code_example_image_cannot_replace_the_rendered_caption() -> None:
    for tag in ("pre", "code"):
        slide = n("figure", "", n(tag, "", image(_ALT)), marked("div", "caption-full", _CAPTION))
        assert _CAPTION in md(n("main", "", marked("div", "gallery", "", slide)))


def test_gallery_deduplicates_a_single_caption_paragraph_but_keeps_distinct_paragraphs() -> None:
    full = marked("div", "caption-full", "", n("p", _CAPTION))
    slide = n("figure", "", image(_ALT), full)
    gallery = marked("section", "gallery", "", slide)
    assert md(n("main", "", gallery)).count(_CAPTION) == 1

    multi = marked("div", "caption-full", "", n("p", _CAPTION), n("p", _CREDIT))
    linked = marked("div", "caption-full", "", n("p", "", n("a", _CAPTION, href="/ridge")))
    slide = n("figure", "", image(_ALT), multi, linked)
    markdown = md(n("main", "", marked("section", "gallery", "", slide)))
    assert f"{_CAPTION}\n\n{_CREDIT}" in markdown
    assert f"[{_CAPTION}](https://example.com/ridge)" in markdown
