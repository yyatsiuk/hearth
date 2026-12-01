"""A word the question names is shown where the page has it, or stated absent in one line."""

from datetime import UTC, datetime

import pytest

from hearth.document_output import render_document
from hearth.models import Document
from hearth.passage_blocks import blocks
from hearth.passage_literal import absent_values, asked_terms, literal_blocks, terms_pattern
from hearth.passage_ranking import rank
from hearth.passages import select


def _listing(extra: str = "") -> str:
    theaters = "\n\n".join(
        f"## Theater {n}\n\n- [Hershey (2026)](https://example.com/hershey-{n})\n\n"
        f"  1:00p 4:00p 7:00p\n\n" + "Reserved seating and recliners. " * 12
        for n in range(30)
    )
    return f"# Movie times near Palo Alto\n\n{theaters}\n\n{extra}"


def _doc(markdown: str) -> Document:
    return Document(
        url="https://example.com/times",
        final_url="https://example.com/times",
        status="ok",
        content_type="html",
        tier="browser",
        markdown=markdown,
        fetched_at=datetime(2026, 11, 26, tzinfo=UTC),
    )


def test_a_word_the_page_does_not_have_is_stated_absent_in_one_line() -> None:
    # fandango.com, 2026-11-26: "Wicked" on a 201,848-character page came back as
    # "Nothing matched the query" with a map of headings, which did not say whether
    # the film was listed.
    excerpt = select(_listing(), "Wicked", 30_000)
    assert not excerpt.matched and 'does not contain "Wicked"' in excerpt.absent
    reply = render_document(_doc(_listing()), 30_000, query="Wicked")
    lines = [line for line in reply.splitlines() if "does not contain" in line]
    assert len(lines) == 1 and lines[0].startswith(
        f"Nothing matched the query: the text read ({len(_listing().split()):,} words) "
        'does not contain "Wicked".'
    )
    # The notice and the whole short page still make a compact reply.
    assert len(render_document(_doc("# A\n\nOne line.\n\n# B\n\nTwo."), 30_000, query="x9z")) < 600


def test_a_word_only_in_an_image_caption_is_found_with_its_neighbours() -> None:
    caption = "- [Image: Wicked: For Good poster]\n\n  2:10p 6:40p"
    excerpt = select(_listing(caption), "Wicked", 3_000)
    assert excerpt.matched and not excerpt.absent
    assert "Wicked: For Good" in excerpt.text and "6:40p" in excerpt.text


def test_short_timetable_matches_its_heading_and_names_the_missing_destination() -> None:
    page = "## Departures from Pine Valley Station\n\n06:15 06:45 07:15"
    reply = render_document(
        _doc(page), 1500, query="Pine Valley Station towards Harbor: first departure time?"
    )
    assert "Nothing matched" not in reply
    assert 'does not contain "Harbor"' in reply
    assert page in reply
    reply = render_document(_doc(page), 1500, query="pine valley station departures today")
    assert "Nothing matched" not in reply and page in reply
    miss = render_document(_doc(page), 1500, query="Harbor fares")
    assert "Nothing matched the query:" in miss and '"Harbor fares"' in miss
    unrelated = select(
        "## Acme\n\nWelcome.\n\nContact us online.",
        "Acme staff health coverage enrollment requirements",
        1500,
    )
    assert not unrelated.matched
    # A single incidental heading word cannot make unrelated names match.
    miss = render_document(_doc(page), 1500, query="Harbor Magnolia Station ferry schedules")
    assert "Nothing matched the query:" in miss


def test_names_and_codes_of_a_longer_question_are_stated_absent() -> None:
    # dor.wa.gov, 2026-11-26: Seattle was not among the table's first 100 rows, and the
    # reply showed Auburn and Bothell rows without saying so.
    rows = "\n".join(f"| King | Town {n} | {1800 + n} | .1050 |" for n in range(1, 60))
    page = "# Rates\n\n| County | Location | Code | Rate |\n| --- | --- | --- | --- |\n" + rows
    excerpt = select(page, "[private text removed]", 1500)
    assert '"Seattle", "1726"' in excerpt.absent
    assert select(page, "Town 7 King County rate 1807", 1500).absent == ""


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
    # msg.com calendar, 2026-11-26: "819 words" in the status line and "of 1,273 words" in
    # the passages line, for one reading (link addresses and captions count in Markdown).
    markdown = _listing()
    doc = _doc(markdown)
    doc = doc.model_copy(update={"stats": doc.stats.model_copy(update={"words": 1000})})
    reply = render_document(doc, 3000, query="Wicked")
    status = next(line for line in reply.splitlines() if line.startswith("Status:"))
    passages = next(line for line in reply.splitlines() if line.startswith("Passages for"))
    total = f"{len(markdown.split()):,} words"
    assert total in status and f"of {total}" in passages
    assert f"the text read ({total})" in reply


def test_a_short_or_long_form_of_a_word_is_not_stated_absent() -> None:
    # dmv.ca.gov and urgentcarelocations.org, 2026-11-26: "[private text removed]"
    # and ""Sunday"" while the pages wrote "Nov." and "Sun", and a tester took it as true.
    days = "\n\n".join(f"- {d} Nov. {n}: 8am-5pm" for n, d in enumerate(("Mon", "Tue", "Sun"), 22))
    filler = "\n\n".join(f"Paragraph {n} about services at the office." for n in range(60))
    page = f"# Field office\n\n{filler}\n\n## Hours\n\n{days}\n\n- R&B night on Fri\n\n{filler}"
    excerpt = select(page, "Sunday November hours Wednesday", 1500)
    assert '"Wednesday"' in excerpt.absent and "Sunday" not in excerpt.absent
    assert "November" not in excerpt.absent and "Sun Nov. 24" in excerpt.text
    # Singular and plural, "&" and "and", a number with or without its separator.
    assert select(page, "Offices R and B Paragraphs 8am", 1500).absent == ""
    assert select("# A\n\nThe fee is 1,726 dollars.", "Fee 1726", 1500).absent == ""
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
    # A link destination alone cannot prove the page prints the name.
    other = f"# Builds\n\nThese builds support {near_misses} today. [Guide](/docs/{term})"
    assert f'does not contain "{term}".' in select(other, query, 1500).absent
    assert not select(other, term, 1500).matched


def test_a_kind_of_value_the_page_never_states_is_said_once() -> None:
    # msg.com Jingle Ball, 2026-11-26: the page gives a date and no price or time; the
    # reply to "[private text removed]" was only the "Mobile Tickets" note.
    tips = "\n\n".join(f"### Tip {n}\n\nArrive early for event {n}." for n in range(80))
    page = f"# Jingle Ball\n\nComes to the Garden on Friday, December 11.\n\n{tips}"
    excerpt = select(page, "[private text removed]", 1500)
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
