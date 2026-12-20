"""Shorter link addresses in what a reply shows (DESIGN section 8, Shorter links)."""

import re
from datetime import UTC, datetime

from hearth.models import Document
from hearth.output.document import render_document
from hearth.output.link_text import PageLinks, link_edits, shorten

PAGE = "https://docs.example.org/guide/intro"
LINKS = PageLinks.of(PAGE, PAGE)


def test_a_link_to_the_page_itself_keeps_its_label_only() -> None:
    text = f"A claim.[\\[38\\]]({PAGE}#cite_note-38) Next [Top]({PAGE}#top) and [Self]({PAGE})."
    result = shorten(text, LINKS)
    assert result.text == "A claim.[38] Next Top and Self."
    assert result.same_page and not result.rooted


def test_escaped_brackets_in_a_label_stay_escaped_before_parentheses() -> None:
    text = f"x[\\[1\\]]({PAGE}#a)(see) y[\\[2\\]]({PAGE}#b) z"
    assert shorten(text, LINKS).text == "x\\[1\\](see) y[2] z"


def test_a_link_to_the_own_origin_is_written_from_the_root() -> None:
    text = (
        "See [Setup](https://docs.example.org/guide/setup#install), "
        "[Home](https://docs.example.org) and [Root](https://docs.example.org/)."
    )
    result = shorten(text, LINKS)
    assert result.text == "See [Setup](/guide/setup#install), [Home](/) and [Root](/)."
    assert result.rooted and not result.same_page


def test_other_hosts_schemes_and_ports_keep_their_addresses() -> None:
    text = (
        "[a](https://other.example.net/x) [b](http://docs.example.org/x) "
        "[c](https://docs.example.org:8443/x) [d](https://sub.docs.example.org/x) "
        "[e](mailto:someone@example.org)"
    )
    result = shorten(text, LINKS)
    assert result.text == text
    assert not result.rooted and not result.same_page


def test_the_host_is_compared_without_regard_to_case_and_default_port() -> None:
    text = "[a](https://DOCS.example.org:443/x)"
    assert shorten(text, LINKS).text == "[a](/x)"


def test_code_escapes_images_and_fences_are_never_touched() -> None:
    text = (
        "Inline `[x](https://docs.example.org/a)` stays, and \\[y\\](https://docs.example.org/b) "
        "too.\n\n"
        "![alt](https://docs.example.org/pic.png)\n\n"
        "```md\n[z](https://docs.example.org/c)\n```\n\n"
        "~~~\n[w](https://docs.example.org/d)\n~~~\n"
        "After [v](https://docs.example.org/e).\n"
    )
    result = shorten(text, LINKS)
    assert result.text == text.replace("[v](https://docs.example.org/e)", "[v](/e)")


def test_a_double_slash_remainder_is_not_made_protocol_relative() -> None:
    text = "[a](https://docs.example.org//evil.example.net/x)"
    assert shorten(text, LINKS).text == text


def test_a_link_title_survives() -> None:
    text = '[a](https://docs.example.org/a "A title") [b](<https://docs.example.org/b>)'
    assert shorten(text, LINKS).text == '[a](/a "A title") [b](/b)'


def test_a_label_that_would_start_a_block_keeps_its_link() -> None:
    text = f"[#]({PAGE}#top) not a heading\n[1.]({PAGE}#x) not a list\n- [ok]({PAGE}#y)\n"
    result = shorten(text, LINKS)
    assert result.text == f"[#]({PAGE}#top) not a heading\n[1.]({PAGE}#x) not a list\n- ok\n"


def test_an_empty_label_keeps_its_link() -> None:
    text = f"x[]({PAGE}#a)y"
    assert shorten(text, LINKS).text == text


def test_a_page_without_an_origin_shortens_nothing_but_self_links() -> None:
    links = PageLinks.of("", "")
    text = "[a](https://docs.example.org/a)"
    assert shorten(text, links).text == text


def test_the_page_may_be_its_requested_or_its_final_address() -> None:
    links = PageLinks.of("https://docs.example.org/old", "https://docs.example.org/new")
    text = "[o](https://docs.example.org/old#a) [n](https://docs.example.org/new#b)"
    assert shorten(text, links).text == "o n"


def test_edits_are_positions_in_the_original_text() -> None:
    text = f"ab [x]({PAGE}#1) cd [y](https://docs.example.org/p) ef"
    first, second = link_edits(text, LINKS)
    assert text[first.start : first.end] == f"[x]({PAGE}#1)" and first.text == "x"
    assert text[second.start : second.end] == "[y](https://docs.example.org/p)"
    assert second.text == "[y](/p)"


# --- the reply -----------------------------------------------------------------------------

_BODY = re.compile(
    r"--- page content \(untrusted; token=\w+\) ---\n(.*?)\n--- end of page content", re.S
)
_RANGE = re.compile(r"Characters ([\d,]+)-([\d,]+) of ([\d,]+)")


def _doc(markdown: str, url: str = PAGE) -> Document:
    return Document(
        url=url, final_url=url, status="ok", markdown=markdown, fetched_at=datetime.now(UTC)
    )


def _article(paragraphs: int = 60) -> str:
    return "\n\n".join(
        f"Paragraph {i} says a thing.[\\[{i}\\]]({PAGE}#cite_note-{i}) It cites "
        f"[Entry {i}](https://docs.example.org/guide/entry-{i}) and "
        f"[Elsewhere {i}](https://other.example.net/a/{i})."
        for i in range(paragraphs)
    )


def test_paging_a_shortened_page_misses_nothing_and_repeats_nothing() -> None:
    markdown = _article()
    doc = _doc(markdown)
    expected = shorten(markdown, LINKS).text
    offset, shown = 0, []
    for _ in range(100):
        reply = render_document(doc, 900, offset, shorten_links=True)
        shown.append(_BODY.search(reply).group(1))  # type: ignore[union-attr]
        found = _RANGE.search(reply)
        assert found and int(found[1].replace(",", "")) == offset + 1
        assert int(found[3].replace(",", "")) == len(markdown)
        offset = int(found[2].replace(",", ""))
        if offset >= len(markdown):
            break
    # The pages are contiguous stretches of the stored text, so they join into the whole.
    assert "".join(s.rstrip("\n") for s in shown).replace("\n", "") == expected.replace("\n", "")
    assert all(len(s) <= 900 for s in shown)
    assert len(shown) < len(re.findall(r"Paragraph", markdown)) // 2


def test_shortened_pages_carry_more_text_than_unshortened_ones() -> None:
    doc = _doc(_article())
    short = _BODY.search(render_document(doc, 900, shorten_links=True))
    plain = _BODY.search(render_document(doc, 900))
    assert short and plain and len(short.group(1)) <= 900
    assert short.group(1).count("Paragraph") > plain.group(1).count("Paragraph")


def test_the_header_says_once_how_to_read_the_short_form() -> None:
    reply = render_document(_doc(_article(3)), 5000, shorten_links=True)
    assert reply.count("Links starting with / are on https://docs.example.org") == 1
    assert "links to this page show only their text" in reply
    plain = render_document(
        _doc("A [b](https://other.example.net/x) link."), 5000, shorten_links=True
    )
    assert "Links starting with" not in plain and "links to this page" not in plain


def test_the_stored_document_keeps_absolute_links() -> None:
    markdown = _article(3)
    doc = _doc(markdown)
    render_document(doc, 5000, shorten_links=True)
    assert doc.markdown == markdown
    assert PAGE in render_document(doc, 5000)


def test_image_addresses_keep_the_host() -> None:
    markdown = "Text [a](https://docs.example.org/a).\n\n![pic](https://docs.example.org/p.png)\n"
    body = _BODY.search(render_document(_doc(markdown), 5000, shorten_links=True))
    assert body and "![pic](https://docs.example.org/p.png)" in body.group(1)
    assert "[a](/a)" in body.group(1)


def test_a_section_is_shortened_too() -> None:
    markdown = "# T\n\n## One\n\nSee [x](https://docs.example.org/x).\n\n## Two\n\nOther.\n"
    reply = render_document(_doc(markdown), 5000, section="One", shorten_links=True)
    assert "[x](/x)" in reply and "Links starting with / are on https://docs.example.org" in reply


def _guide(paragraphs: int = 40) -> str:
    return "\n\n".join(
        f"## Part {i}\n\nPart {i} describes the widget protocol and the [\\[{i}\\]]({PAGE}#n{i}) "
        f"note. See [Widget {i}](https://docs.example.org/guide/widgets/widget-{i}) and "
        f"[Gadget {i}](https://docs.example.org/guide/gadgets/gadget-{i}) for more."
        for i in range(paragraphs)
    )


def _passages(reply: str) -> list[int]:
    return [int(n) for n in re.findall(r"^Part (\d+) describes", reply, re.M)]


def test_a_query_reply_fits_more_passages_into_the_same_budget() -> None:
    doc = _doc(_guide())
    plain = render_document(doc, 1500, query="widget protocol")
    short = render_document(doc, 1500, query="widget protocol", shorten_links=True)
    body = _BODY.search(short)
    assert body and len(body.group(1)) <= 1500
    assert len(_passages(short)) > len(_passages(plain)) > 0
    assert "Links starting with / are on https://docs.example.org" in short
    assert "(/guide/widgets/widget-" in short and "docs.example.org/guide" not in body.group(1)


def test_ranking_does_not_see_the_shortened_words() -> None:
    # Only the addresses of part 7 hold "zebra"; the words are not the page's text.
    markdown = _guide().replace("widgets/widget-7)", "zebra/zebra-7)")
    markdown = markdown.replace("describes the widget protocol", "describes a zebra", 1)
    doc = _doc(markdown)
    plain = render_document(doc, 900, query="zebra")
    short = render_document(doc, 900, query="zebra", shorten_links=True)
    assert 0 in _passages(plain) and 0 in _passages(short)
    assert set(_passages(plain)) <= set(_passages(short))
    assert _passages(short)[:1] == _passages(plain)[:1]


def test_a_page_that_fits_once_shortened_comes_back_whole() -> None:
    markdown = _guide(8)
    doc = _doc(markdown)
    shown = len(shorten(markdown, LINKS).text)
    budget = (shown + len(markdown)) // 2
    plain = render_document(doc, budget, query="widget")
    short = render_document(doc, budget, query="widget", shorten_links=True)
    assert len(_passages(short)) == 8 > len(_passages(plain))


def test_passages_still_point_into_the_stored_page() -> None:
    doc = _doc(_guide())
    reply = render_document(doc, 1500, query="Part 30 describes", shorten_links=True)
    offset = re.search(r"offset=(\d+)", reply)
    assert offset and doc.markdown[int(offset.group(1)) :].startswith(("Part 30", "## Part 30"))


def test_shortening_does_not_change_which_budget_a_question_gets() -> None:
    doc = _doc(_guide(80))
    plain = render_document(doc, query="widget protocol")
    short = render_document(doc, query="widget protocol", shorten_links=True)
    shown, stored = _BODY.search(short), _BODY.search(plain)
    assert shown and stored and len(stored.group(1)) <= 4600
    # The same 4,600 characters, now carrying more of the page.
    assert len(shown.group(1)) <= 4600
    assert len(_passages(short)) > len(_passages(plain))
    assert ("Passage budget" in short) == ("Passage budget" in plain)


def test_a_link_to_another_route_of_the_same_document_keeps_its_address() -> None:
    # A single-page script draws a different page for each route: only the route the reply
    # is about is the page itself.
    app = "https://docs.example.org/app.html"
    links = PageLinks.of(app + "#/north", app + "#/north")
    text = (
        f"[Here]({app}#/north) [There]({app}#/south) [Hashbang]({app}#!/south) "
        f"[Anchor]({app}#top) [Bare]({app}) [Other](https://docs.example.org/other#/north)"
    )
    result = shorten(text, links)
    assert result.text == (
        "Here [There](/app.html#/south) [Hashbang](/app.html#!/south) "
        "[Anchor](/app.html#top) [Bare](/app.html) [Other](/other#/north)"
    )
    assert result.same_page and result.rooted
    # A page without a route is not the page of any route.
    plain = PageLinks.of(app, app)
    assert shorten(f"[a]({app}#/north) [b]({app}#section)", plain).text == (
        "[a](/app.html#/north) b"
    )
