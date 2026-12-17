"""Touching inline items are read apart only when the page shows them apart."""

from hearth.engine.extract.inline_text import spaced
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, Rect

H = 18.0


def word(text: str, x: float, y: float = 0.0, w: float = 40.0, h: float = H) -> Node:
    return Node("#text", text=text, rect=Rect(x, y, w, h), styles={"display": "inline"})


def box(tag: str, *children: Node, display: str = "inline") -> Node:
    return Node(tag, styles={"display": display}, children=children)


def read(*children: Node, display: str = "block") -> str:
    return text_content(spaced(Node("div", styles={"display": display}, children=children)))


def pair(left: Node, right: Node, tag: str = "span") -> str:
    return read(box(tag, left), box(tag, right))


# --- separated by the page itself -----------------------------------------------------------


def test_brand_and_model_on_two_lines_read_as_two_words() -> None:
    assert pair(word("YETI", 0), word("Rambler Vacuum", 0, y=20)) == "YETI Rambler Vacuum"


def test_brand_and_model_with_a_gap_between_them_read_as_two_words() -> None:
    assert pair(word("Merrell", 0, w=48), word("Moab 3 Mid", 58)) == "Merrell Moab 3 Mid"


def test_a_link_list_with_each_link_on_its_own_line_reads_apart() -> None:
    links = [box("a", word(name, 0, y=20 * i)) for i, name in enumerate(("Headphones", "Speakers"))]
    assert read(*links) == "Headphones Speakers"


def test_a_comment_between_the_items_does_not_hide_them() -> None:
    comment = Node("#comment")
    left, right = box("span", word("YETI", 0)), box("span", word("Rambler", 0, y=20))
    assert read(left, comment, right) == "YETI Rambler"


# --- one word styled in parts, or no evidence: left as it is ---------------------------------


def test_items_that_touch_on_one_line_are_left_as_they_are() -> None:
    # The two real cards read "MerrellMoab 3 Mid" and "YETIRambler": their boxes abut.
    assert pair(word("Merrell", 0, w=48), word("Moab 3 Mid", 48)) == "MerrellMoab 3 Mid"
    assert pair(word("YETI", 0, w=30), word("Rambler", 30)) == "YETIRambler"


def test_a_page_read_without_boxes_is_left_as_it_is() -> None:
    plain = Node("#text", text="YETI"), Node("#text", text="Rambler")
    assert read(box("span", plain[0]), box("span", plain[1])) == "YETIRambler"


def test_a_word_cut_in_a_box_too_narrow_for_its_letters_is_not_split() -> None:
    # A clipped one-pixel column wraps "recordings" after "recording": no break was meant.
    assert (
        pair(word("recording", 3, w=0.7, h=14), word("s/mo", 3, y=18, w=1.0, h=6))
        == "recordings/mo"
    )


def test_a_drop_cap_is_not_split_from_its_word() -> None:
    cap = Node("span", styles={"display": "block"}, children=(word("T", 0, w=30, h=54),))
    assert read(cap, box("span", word("he quick fox", 38))) == "The quick fox"


def test_inline_markup_inside_a_word_is_not_split() -> None:
    assert pair(word("un", 0, w=16), word("believable", 16, w=70), "b") == "unbelievable"
    assert pair(word("i", 0, w=4), word("Phone", 4, w=36), "b") == "iPhone"
    assert pair(word("H", 0, w=10), word("2", 10, y=6, w=6, h=12), "sub") == "H2"
    assert pair(word("foo", 0, w=24), word("bar", 26, w=24), "mark") == "foobar"


def test_a_footnote_mark_stays_on_its_word_even_with_a_margin() -> None:
    assert pair(word("word", 0, w=30), word("1", 34, y=-4, w=6, h=11), "sup") == "word1"
    assert pair(word("word", 0, w=30), word("1", 30, y=-4, w=6, h=11), "sup") == "word1"


def test_what_follows_a_long_paragraph_on_its_last_line_is_not_split() -> None:
    # A text's box covers all its lines, so the next item starts far below its top.
    for lines in (2, 3, 4, 10):
        last = (lines - 1) * 20.0

        def after(left: str, tag: str, right: Node, tall: float = lines * 20.0) -> str:
            return read(word(f"It runs on and ends in {left}", 0, w=600, h=tall), box(tag, right))

        assert after("H", "sub", word("2", 200, y=last + 6, w=6, h=12)).endswith("in H2")
        assert after("word", "sup", word("1", 200, y=last, w=6, h=11)).endswith("in word1")
        assert after("un", "b", word("believable", 200, y=last, w=70)).endswith("in unbelievable")


def test_thai_text_that_wraps_is_not_split() -> None:
    assert pair(word("\u0e01\u0e23", 500), word("\u0e21\u0e2b\u0e32", 0, y=20)) == (
        "\u0e01\u0e23\u0e21\u0e2b\u0e32"
    )


def test_two_numbers_on_two_lines_or_far_apart_are_two_numbers() -> None:
    # A version over its age ("Version 12.52" / "2d ago") read "Version 12.522d ago".
    for display in ("block", "flex"):
        version, below = word("Version 12.52", 0, w=90), word("2d ago", 0, y=22)
        assert read(box("span", version), box("time", below), display=display) == (
            "Version 12.52 2d ago"
        )
        beside = word("2d ago", 300)
        assert read(box("span", version), box("time", beside), display=display) == (
            "Version 12.52 2d ago"
        )


def test_the_boxed_digits_of_one_number_stay_one_number() -> None:
    for display in ("block", "flex"):
        digits = [box("span", word(d, 28.0 * i, w=20, h=24)) for i, d in enumerate("1984")]
        assert read(*digits, display=display) == "1984"


def test_prices_and_percentages_in_parts_are_not_touched() -> None:
    assert (
        read(
            box("span", word("$", 0, w=8)), box("span", word("49", 8)), box("span", word(".99", 48))
        )
        == "$49.99"
    )
    assert pair(word("10", 0, w=16), word("%", 16, y=20, w=10)) == "10%"


def test_code_is_never_spaced() -> None:
    code = Node("pre", children=(box("span", word("let", 0)), box("span", word("x", 0, y=20))))
    assert text_content(spaced(code)) == "letx"


def test_items_of_a_flex_row_are_still_kept_apart() -> None:
    row = read(
        box("span", word("Saturday", 0, w=60)), box("span", word("9:00 am", 60)), display="flex"
    )
    assert row == "Saturday 9:00 am"
