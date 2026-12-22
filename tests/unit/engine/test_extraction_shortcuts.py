"""The shortcuts that let a tree pass skip work answer as the full pass would."""

import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import product

from hearth.engine import content
from hearth.engine.extract.code.blocks import _is_code_line_container
from hearth.engine.extract.distiller import _visible_tree, _VisibleContext, distill
from hearth.engine.extract.hidden_text import _with_noscript, _with_revealed
from hearth.engine.extract.markdown import _escape_block_starts, to_markdown
from hearth.engine.extract.promoted_links import _enough_paid
from hearth.engine.extract.selection.selected import _has_control
from hearth.engine.extract.text_leaf import only_text
from hearth.engine.snapshot.dom import flatten_dom, text_content, with_children
from hearth.engine.snapshot.page import Node, PageSnapshot, Rect, walk
from hearth.models import ScrapeOptions
from hearth.text.links import link_cleaner
from tests.unit.engine.test_extraction import md, n

SENTENCE = "The reading room opens early and stays open while anyone is still at a desk. "


def nested(node: Node, depth: int = 6) -> Node:
    for _ in range(depth):
        node = n("div", "", n("p", "A neighbour with nothing special in it."), node)
    return node


def snapshot(root: Node, url: str = "https://example.com/docs/") -> PageSnapshot:
    return PageSnapshot(url=url, final_url=url, root=n("body", "", root))


def test_bare_text_is_kept_or_dropped_as_any_other_text_is() -> None:
    styles: list[dict[str, str]] = [
        {},
        {"visibility": "hidden"},
        {"visibility": "collapse"},
        {"display": "none"},
        {"opacity": "0"},
        {"content-visibility": "auto"},
        {"color": "red"},
    ]
    flags = (False, True)
    cases = product(styles, (Rect(0, 0, 10, 10), None), flags, flags, flags)
    for style, rect, was_visible, reveal, deferred in cases:
        bare = Node("#text", text="word", rect=rect, styles=style, was_visible=was_visible)
        # The attribute means nothing to the walk but sends the node down the full path.
        full = replace(bare, attrs={"data-n": "1"})
        context = _VisibleContext(reveal=reveal, deferred_layout=deferred)
        for short, long in (
            (bare, full),
            (n("div", "", bare), n("div", "", full)),
        ):
            quick, quick_count = _visible_tree(short, context)
            slow, slow_count = _visible_tree(long, context)
            case = (style, rect, was_visible, reveal, deferred)
            assert quick_count == slow_count, case
            assert (quick and text_content(quick)) == (slow and text_content(slow)), case


def test_text_a_collapsed_panel_names_is_not_taken_as_plain_text() -> None:
    node = n("div", "words")
    assert only_text(node, {})
    assert not only_text(node, {id(node.children[0]): object()})
    assert not only_text(n("div", "words", n("span", "more")), {})


def chain(depth: int) -> Node:
    node = Node("#text", text="deepest words")
    for _ in range(depth):
        node = Node("div", children=(node,))
    return node


def depth_of(node: Node) -> int:
    return 1 + max(map(depth_of, node.children)) if node.children else 0


def test_only_a_tree_past_the_depth_limit_is_rebuilt() -> None:
    at_limit = Node("body", children=(Node("p"), chain(126)))
    assert flatten_dom(at_limit) is at_limit
    past_limit = Node("body", children=(Node("p"), chain(127)))
    flat = flatten_dom(past_limit)
    assert flat is not past_limit
    assert depth_of(flat) == 127 + 1
    assert text_content(flat) == "deepest words"


def test_a_node_is_kept_only_for_the_very_same_children() -> None:
    first, second = n("p", "one"), n("p", "two")
    node = n("div", "", first, second)
    assert with_children(node, (first, second)) is node
    for children in ((first,), (second, first), (first, replace(second)), ()):
        rebuilt = with_children(node, children)
        assert rebuilt is not node
        assert rebuilt.children == children


def test_words_are_the_tokens_holding_a_letter_or_digit_for_every_character() -> None:
    def defined(text: str) -> int:
        remainder, characters = content._CJK.subn(" ", text)
        return characters + sum(any(map(str.isalnum, t)) for t in remainder.split())

    for start in range(0, sys.maxunicode + 1, 256):
        chars = map(chr, range(start, min(start + 256, sys.maxunicode + 1)))
        text = "".join(f"{char} x{char}y _{char}_{char}" for char in chars)
        assert content.content_units(text) == defined(text), hex(start)


def test_no_line_that_could_open_a_block_is_skipped_by_the_quick_check() -> None:
    codes = range(sys.maxunicode + 1)
    chars = [chr(i) for i in codes if i < 0x3000 or chr(i).isdigit() or chr(i).isspace()]
    for char, indent, heading in product(chars, ("", "  ", "\t"), (False, True)):
        for line in (char * 3, f"{char} x", f"{char}. x", f"{char}) x"):
            text = indent + line
            # A second line turns the quick check off, so this is the patterns' own answer.
            full = _escape_block_starts(f"{text}\n", heading=heading)[:-1]
            assert _escape_block_starts(text, heading=heading) == full, repr(text)


def test_a_formula_deep_in_the_page_is_still_read_as_one() -> None:
    formula = r"$\frac{a}{b}$"
    assert formula in md(nested(n("p", f"The ratio is {formula} here.")))


def test_a_choice_control_deep_in_the_page_is_found() -> None:
    assert not _has_control(nested(n("p", "Nothing to choose here.")))
    assert _has_control(nested(n("select", "")))
    assert _has_control(
        nested(n("button", "Details", **{"aria-expanded": "false", "aria-controls": "more"}))
    )


def test_paid_links_far_apart_and_deep_are_still_counted() -> None:
    page = "https://example.com/story"
    link = n("a", "A partner offer", href=f"https://ads.example.net/c?from={page}")
    assert not _enough_paid(nested(link), page, "example.com")
    both = n("div", "", nested(link), nested(link, 9))
    assert _enough_paid(both, page, "example.com")


def test_a_noscript_block_deep_in_the_page_is_still_shown() -> None:
    words = SENTENCE * 20
    assert _with_noscript(snapshot(nested(n("p", words)))) is None
    found = _with_noscript(snapshot(nested(n("noscript", "", n("p", words)))))
    assert found is not None
    assert any(node.text == words for node in walk(found[0].root))


def test_script_hidden_text_deep_in_the_page_is_still_shown() -> None:
    words = SENTENCE * 20
    assert _with_revealed(snapshot(nested(n("p", words)))) is None
    hidden = replace(n("div", "", n("p", words)), styles={"visibility": "hidden"})
    assert _with_revealed(snapshot(nested(hidden))) is not None


def test_code_lines_holding_a_table_far_down_are_no_code_container() -> None:
    def lines(*extra: Node) -> Node:
        first = n("span", "total = 0", *extra, **{"class": "line"})
        second = n("span", "total += 1", **{"class": "line"})
        return n("div", "", first, second, **{"class": "highlight"})

    assert _is_code_line_container(lines(), highlighter_context=False)
    buried = n("span", "", n("span", "", n("table", "")))
    assert not _is_code_line_container(lines(buried), highlighter_context=False)


def test_each_reading_has_its_own_link_cache() -> None:
    first, second = link_cleaner(), link_cleaner()
    assert first is not second
    assert first("next", "https://one.example/a/") == "https://one.example/a/next"
    assert second("next", "https://two.example/a/") == "https://two.example/a/next"


def test_two_pages_read_at_once_resolve_links_against_their_own_address() -> None:
    def read(host: str) -> str:
        links = (n("p", "", n("a", f"Part {i}", href=f"part-{i}")) for i in range(200))
        page = snapshot(n("main", "", *links), f"https://{host}/docs/")
        return to_markdown(distill(page).tree, ScrapeOptions())

    hosts = ["one.example", "two.example"]
    alone = [read(host) for host in hosts]
    assert "https://one.example/docs/part-7" in alone[0]
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(read, hosts * 8)) == alone * 8
