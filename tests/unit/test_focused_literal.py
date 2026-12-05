"""A word the question names is shown where the page has it, or stated absent in one line."""

from datetime import UTC, datetime

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.literal import (
    absent_terms,
    absent_values,
    asked_terms,
    literal_blocks,
    other_forms,
    terms_pattern,
)
from hearth.answers.passages.ranking import rank
from hearth.answers.passages.select import select
from hearth.models import DocStats, Document
from hearth.output.document import render_document


def _listing(extra: str = "") -> str:
    theaters = "\n\n".join(
        f"## Theater {n}\n\n- [Vellspur (2026)](https://example.com/vellspur-{n})\n\n"
        f"  1:00p 4:00p 7:00p\n\n" + "Reserved seating and recliners. " * 12
        for n in range(30)
    )
    return f"# Movie times near Marn Hollow\n\n{theaters}\n\n{extra}"


def _doc(markdown: str) -> Document:
    return Document(
        url="https://example.com/times",
        final_url="https://example.com/times",
        status="ok",
        content_type="html",
        tier="browser",
        markdown=markdown,
        stats=DocStats(words=1000),
        fetched_at=datetime(2026, 11, 26, tzinfo=UTC),
    )


def test_a_word_the_page_does_not_have_is_stated_absent_in_one_line() -> None:
    # An outline of theater headings alone cannot tell the reader whether the film is listed.
    excerpt = select(_listing(), "Nimveil", 30_000)
    assert not excerpt.matched and 'does not contain "Nimveil"' in excerpt.absent
    reply = render_document(_doc(_listing()), 30_000, query="Nimveil")
    lines = [line for line in reply.splitlines() if "does not contain" in line]
    assert len(lines) == 1 and (
        'Nothing matched the query: the text read (1,000 words) does not contain "Nimveil".'
        in lines[0]
    )
    # The notice and the whole short page still make a compact reply.
    assert len(render_document(_doc("# A\n\nOne line.\n\n# B\n\nTwo."), 30_000, query="x9z")) < 600


def test_a_word_only_in_an_image_caption_is_found_with_its_neighbours() -> None:
    caption = "- [Image: Nimveil: Last Embers poster]\n\n  2:10p 6:40p"
    excerpt = select(_listing(caption), "Nimveil", 3_000)
    assert excerpt.matched and not excerpt.absent
    assert "Nimveil: Last Embers" in excerpt.text and "6:40p" in excerpt.text


def test_short_timetable_matches_its_heading_and_names_the_missing_destination() -> None:
    page = "## Departures from Brindle Quay Station\n\n06:15 06:45 07:15"
    reply = render_document(
        _doc(page), 1500, query="Brindle Quay Station towards Harbor: first departure time?"
    )
    assert "Nothing matched" not in reply
    assert 'does not contain "Harbor"' in reply
    assert page in reply
    reply = render_document(_doc(page), 1500, query="brindle quay station departures today")
    assert "Nothing matched" not in reply and page in reply
    miss = render_document(_doc(page), 1500, query="Harbor fares")
    assert "Nothing matched the query:" in miss and '"Harbor fares"' in miss
    unrelated = select(
        "## Zelquo\n\nWelcome.\n\nContact us online.",
        "Zelquo staff health coverage enrollment requirements",
        1500,
    )
    assert not unrelated.matched
    # A single incidental heading word cannot make unrelated names match.
    miss = render_document(_doc(page), 1500, query="Harbor Wexlark Station ferry schedules")
    assert "Nothing matched the query:" in miss


def test_names_and_codes_of_a_longer_question_are_stated_absent() -> None:
    # The county is present throughout the table. The first query names an absent town
    # and code. The second names both cells of an existing row.
    rows = "\n".join(f"| Wexmere | Town {n} | {4800 + n} | .0875 |" for n in range(1, 60))
    page = "# Rates\n\n| County | Location | Code | Rate |\n| --- | --- | --- | --- |\n" + rows
    excerpt = select(page, "Fenquay Wexmere County rate 4732 effective", 1500)
    assert '"Fenquay", "4732"' in excerpt.absent
    assert select(page, "Town 7 Wexmere County rate 4807", 1500).absent == ""


def test_a_quoted_phrase_the_page_prints_counts_only_as_that_phrase() -> None:
    # api.congress.gov, 2026-11-26: "artificial intelligence" matched FISA bills on
    # "intelligence" alone.
    page = blocks(
        "# Laws\n\nForeign intelligence surveillance act.\n\n"
        "A study of artificial intelligence in agencies.",
        30_000,
    )
    _, evidence = rank(page, '"artificial intelligence" laws', 30_000, {}, phrases=True)
    lone, phrase = evidence.body[0], evidence.body[1]
    assert not lone and '"artificial intelligence"' in phrase
    # A phrase the page never prints keeps its words.
    _, evidence = rank(page, '"machine intelligence"', 30_000, {}, phrases=True)
    assert evidence.body[0] and evidence.body[1]


def test_the_passages_line_counts_words_as_the_status_line_does() -> None:
    # Both lines use the document word count, even when Markdown adds links and captions.
    markdown = _listing()
    doc = _doc(markdown)
    reply = render_document(doc, 3000, query="Nimveil")
    status = next(line for line in reply.splitlines() if line.startswith("Status:"))
    passages = next(line for line in reply.splitlines() if line.startswith("Passages for"))
    total = "1,000 words"
    assert total in status and f"of {total}" in passages
    assert f"the text read ({total})" in reply


def test_a_short_or_long_form_of_a_word_is_not_stated_absent() -> None:
    # The page prints the abbreviated names for two of the three requested calendar terms.
    days = "\n\n".join(f"- {d} Nov. {n}: 8am-5pm" for n, d in enumerate(("Mon", "Tue", "Sun"), 22))
    filler = "\n\n".join(f"Paragraph {n} about services at the office." for n in range(60))
    page = f"# Field office\n\n{filler}\n\n## Hours\n\n{days}\n\n- R&B night on Fri\n\n{filler}"
    excerpt = select(page, "Sunday November hours Wednesday", 1500)
    assert '"Wednesday"' in excerpt.absent and "Sunday" not in excerpt.absent
    assert "November" not in excerpt.absent and "Sun Nov. 24" in excerpt.text
    # Singular and plural, "&" and "and", a number with or without its separator.
    assert select(page, "Offices R and B Paragraphs 8am", 1500).absent == ""
    assert select("# A\n\nThe fee is 4,732 dollars.", "Fee 4732", 1500).absent == ""
    assert '"Wednesday"' in select(page, "Wednesday", 1500).absent


@pytest.mark.parametrize("printed", ["1.20", "v1.20", "v1.20.4", "1.20-rc.1", "v1.20.4-rc.1"])
def test_a_release_number_matches_whole_leading_components(printed: str) -> None:
    page = f"# Migration notes\n\nSupport for `{printed}` starts here."
    assert select(page, "breaking changes since 1.20", 1500).absent == ""
    assert select(page, "1.20", 1500).matched


@pytest.mark.parametrize(
    ("term", "printed", "near_misses"),
    [
        ("1.20", "v1.20", "11.20, v1.201, 2.1.20 and 1/20"),
        ("v1.20.4-rc.1", "v1.20.4-rc.1", "v1.20.4-rc.10 and an unrelated rc.1"),
        ("1.20.4", "v1.20.4", "v1.20 and 1.20.40"),
        ("C++", "C++", "C, C+ and C+++"),
        (".NET", ".NET", "the net, Planet.NET and .network"),
        ("node.js", "Node.js", "node js, node-js, node.jsx and cache.node.js.map"),
        ("--flag", "--flag=yes", "flag, -flag, --flagship and --flag-name"),
        ("foo_bar", r"foo\_bar", "foo bar, foo-bar and foo_bar_baz"),
        ("Map.of", "Map.of()", "map of places and Map.ofEntries()"),
    ],
)
def test_a_technical_term_keeps_its_spelling_in_presence_and_absence_checks(
    term: str, printed: str, near_misses: str
) -> None:
    query = f"which builds support {term} today?"
    page = f"# Builds\n\nThese builds support {printed} today."
    assert not select(page, query, 1500).absent
    # Substrings of longer identifiers are not a match, but cannot be called absent.
    other = f"# Builds\n\nThese builds support {near_misses} today. [Guide](/docs/{term})"
    assert not select(other, query, 1500).absent
    assert not select(other, term, 1500).matched
    # A link destination alone cannot prove the page prints the name.
    assert f'does not contain "{term}".' in select(f"[Guide](/docs/{term})", query, 1500).absent


def test_a_kind_of_value_the_page_never_states_is_said_once() -> None:
    # A dated event can list the doors time, the price, both, or neither.
    tips = "\n\n".join(f"### Tip {n}\n\nArrive early for event {n}." for n in range(80))
    page = f"# Quill Lantern Revue\n\nComes to Vellwick Hall on Friday, December 11.\n\n{tips}"
    excerpt = select(page, "doors time show price tickets from", 1500)
    assert excerpt.absent.endswith("does not contain a price or a clock time.")
    assert select(page + "\n\nDoors open at 7:00pm.", "doors time", 1500).absent == ""


def test_plain_numbers_under_a_price_title_state_a_price() -> None:
    # eia.gov, 2026-11-30: "does not contain a price" of a table of prices printed as
    # "3.642" under "Weekly U.S. Regular ... Gasoline Prices (Dollars per Gallon)".
    weekly = (
        "Weekly Regular Retail Gasoline Prices (Dollars per Gallon)\n\n"
        "Year-Month Week 1 Week 2\n\nEnd Date Value End Date Value\n\n"
        "2026-Sep 09/07 4.157 09/14 4.319\n\n2026-Oct 10/05 4.354 10/12 4.331\n\n"
        "2026-Nov 11/02 4.153 11/09 3.995\n"
    )
    assert absent_values(weekly, "latest week regular gasoline price") == ()
    assert select(f"# Fuel\n\n{weekly}", "regular gasoline price", 1500).absent == ""
    table = "| Grade | Price |\n| --- | --- |\n| Regular | 3.64 |\n| Midgrade | 4.10 |\n"
    assert absent_values(f"# Fuel\n\n{table}| Premium | 4.49 |\n", "gas price") == ()
    # What the line was built for stays: no number under a price title, or numbers that
    # are not said to be prices.
    rates = "| Week | Rate (%) |\n| --- | --- |\n| 1 | 6.21 |\n| 2 | 6.18 |\n| 3 | 6.30 |\n"
    assert absent_values(f"# Rates\n\n{rates}", "price") == ("a price",)
    tickets = "# Ticket prices\n\nOn sale Friday, December 11.\n"
    assert absent_values(tickets, "price") == ("a price",)


@pytest.mark.parametrize("term", ["10月", "3站", "2セット", "3ค่า", "2ຄ່າ", "2ខ្មែរ", "3ပြင်"])
def test_unspaced_literals_keep_digits_and_vowel_marks_inside_a_run(term: str) -> None:
    printed = f"前{term}後"
    page = f"## 指図\n\n[Image: {printed}]"
    assert asked_terms(term).terms == (term,)
    assert not select(page, term, 400).absent
    assert literal_blocks(blocks(page, 400), (term,)) == (0,)
    pattern = terms_pattern((term,))
    assert pattern and pattern.search(printed)
    # A link target alone is outside the read text.
    assert term in select(f"## 指図\n\n[画像](/img/{term})", term, 400).absent


def test_a_mixed_script_literal_must_appear_contiguously() -> None:
    page = "# Calendar\n\nThe label 10 is printed beside 月."
    assert '"10月"' in select(page, "10月", 400).absent


def test_plain_formula_finds_marked_subscripts_and_keeps_powers_distinct() -> None:
    source = "The atmosphere contains CH₄ at a ratio of 10⁻² and CO₂ at 10⁷ bar."
    page = _listing(source)
    for query in ("CH4", "CO₂", "atmosphere ratio CH4 CO2"):
        excerpt = select(page, query, 1200)
        assert source in excerpt.text and not excerpt.absent
    assert literal_blocks(blocks(page, 1200), ("CH4",))
    assert 'does not contain "107"' in select(page, "107", 1200).absent


@pytest.mark.parametrize("query", ["xn+1", "Kzz"])
def test_plain_spelling_selects_the_passage_with_its_script_markup(query: str) -> None:
    source = "The model uses x<sup>n+1</sup> and K<sub>zz</sub> for diffusion."
    page = _listing(source)
    excerpt = select(page, query, 1200)
    assert excerpt.matched and not excerpt.absent and source in excerpt.text


@pytest.mark.parametrize("query", ["sup", "sub", "107", "107.5"])
def test_script_delimiters_do_not_supply_printed_words_or_numbers(query: str) -> None:
    page = "Compute x<sup>n+1</sup> using K<sub>zz</sub> at 10⁷ and 10<sup>7.5</sup>."
    excerpt = select(page, query, 1200)
    assert not excerpt.matched and f'does not contain "{query}"' in excerpt.absent


@pytest.mark.parametrize(
    "printed",
    [r"K\<sub\>zz\</sub\>", "```K<sub>zz</sub>```", "~~~html\nK<sub>zz</sub>\n~~~"],
)
def test_literal_html_examples_keep_the_tag_name_in_their_spelling(printed: str) -> None:
    page = f"{printed}\n\nThe second variable is P<sub>avg</sub>."
    for query, matched in [("sub", True), ("Kzz", False), ("Pavg", True)]:
        excerpt = select(page, query, 1200)
        assert excerpt.matched == matched
        assert bool(excerpt.absent) != matched


@pytest.mark.parametrize(
    ("written", "query"),
    [
        ("*K*<sub>zz</sub>", "Kzz"),
        ("K<sub>*zz*</sub>", "Kzz"),
        ("K<sub>[zz](https://example.org/index)</sub>", "Kzz"),
        ("1*st*", "1st"),
        ("K<sub>*[zz](https://example.org/index)*</sub>", "Kzz"),
    ],
)
def test_script_lookup_uses_visible_emphasis_and_link_labels(written: str, query: str) -> None:
    source = f"The entry is {written}."
    excerpt = select(_listing(source), query, 1200)
    assert excerpt.matched and not excerpt.absent and source in excerpt.text


def test_quoted_fence_preserves_tags_and_formatted_power_keeps_numeric_boundary() -> None:
    page = "> ~~~html\n>K<sub>zz</sub>\n> ~~~\n\nPower: 10<sup>*7.5*</sup>."
    assert select(page, "sub", 1200).matched
    assert not select("1[details](https://example.org/)", "1details", 1200).matched
    for term in ("Kzz", "107.5"):
        assert not select(page, term, 1200).matched


def test_operator_after_script_is_part_of_the_searchable_expression() -> None:
    source = "The sum is x<sup>n+1</sup>+m."
    excerpt = select(_listing(source), '"xn+1+m"', 1200)
    assert excerpt.matched and not excerpt.absent and source in excerpt.text


def test_missing_word_notice_checks_substrings_of_the_normalised_reading() -> None:
    page = "# Handbook\n\nNorthＳｈｏｒｅ\n\n| Fee | 1,720円 |\n\n[Guide](/Meadow)"  # noqa: RUF001 - fullwidth term
    excerpt = select(page, "Shore 1,720 Meadow Ridge", 1500)
    assert excerpt.absent.endswith('does not contain "Meadow", "Ridge".')
    # A substring of a different identifier still is not an exact passage match.
    near = select("Only foo_bar_extra is available.", "foo_bar", 1500)
    assert not near.matched and not near.absent


def test_reusing_a_question_does_not_reuse_another_pages_words() -> None:
    asked = asked_terms("Sunday")
    assert absent_terms("Open Sun", asked) == ()
    assert other_forms("Open Sun", asked) == (("sun",), ())
    assert absent_terms("Closed [today](https://example.org/sunday)", asked) == ("Sunday",)
    assert other_forms("Open Sunday", asked) == ((), ())
