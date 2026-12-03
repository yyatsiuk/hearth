"""The same printed word or number selects its passage and settles its absence notice."""

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.literal import asked_terms, literal_blocks
from hearth.answers.passages.select import select


def _page(line: str) -> str:
    filler = "\n\n".join(f"Spare row {n} covers the factory floor." for n in range(24))
    return f"# Register\n\n{filler}\n\n{line}\n\n{filler}"


@pytest.mark.parametrize("written", ["1,699", "1.699", "1 699", "1\u2019699", "1699"])
def test_grouped_number_is_one_term_for_ranking_and_notices(written: str) -> None:
    line = f"The register contains {written} samples."
    markdown = _page(line)
    for term in (written, "1699"):
        query = f"audited sample totals {term}"
        assert asked_terms(query).terms == (term,)
        excerpt = select(markdown, query, 220)
        assert excerpt.matched and line in excerpt.text and not excerpt.absent
        assert literal_blocks(blocks(markdown, 220), (term,))
    larger = "There were 21,699 samples and 699 sheets."
    miss = select(_page(larger), written, 220)
    assert not miss.matched
    assert (f'"{written}"' in miss.absent) == (written not in larger)
    assert not select(_page("Total: 1 699 000."), written, 220).matched


@pytest.mark.parametrize(
    ("query", "printed", "missing"),
    [
        ("서울역 첫차 시간표", "열차시간표", ("서울역", "첫차")),
        ("青空麺 代金 円", "自家製青空麺です", ("代金", "円")),
        ("Feiertage", "An den Feiertagsöffnungszeiten gibt es Änderungen.", ()),
        ("Feiertage", "An den Feiertagen bleibt das Büro zu.", ()),
        ("Weihnachten", "Die Weihnachtsruhe gilt bis Januar.", ()),
        ("Gebühr", "Der Gebührenrahmen beträgt zehn Euro.", ()),
        ("Speisekarte", "Die Speisekarten liegen im Hof.", ()),
    ],
)
def test_printed_compound_selects_the_passage_and_names_missing_terms(
    query: str, printed: str, missing: tuple[str, ...]
) -> None:
    excerpt = select(_page(printed), query, 205)
    assert excerpt.matched and printed in excerpt.text
    assert [t for t in query.split() if f'"{t}"' in excerpt.absent] == list(missing)


@pytest.mark.parametrize(
    ("term", "near_miss"),
    [
        ("Preis", "Die Prellung ist verheilt."),
        ("Rat", "Das Rathaus öffnet."),
        ("Wicked", "Wickedness is a theme."),
        ("Office", "There are Officer items."),
        ("speaker", "The author speaks volumes."),
        ("시간표", "열차시간과 목록표"),
        ("青空麺", "青空の麺"),
    ],
)
def test_a_short_stem_or_scattered_script_fragment_does_not_match(
    term: str, near_miss: str
) -> None:
    excerpt = select(_page(near_miss), term, 200)
    assert not excerpt.matched
    assert (f'"{term}"' in excerpt.absent) == (term not in near_miss)


def test_matching_pdf_menu_entry_stands_on_its_own_when_its_price_is_in_the_heading() -> None:
    dish = "# Roast turnip with barley and herbs ...... 17,50 €"
    markdown = f"# Supper\n\n# Salad and beets ...... 5,50 €\n\n{dish}\n\n# Pear tart .... 6,80 €"
    excerpt = select(markdown, "Kohlrabi turnip", 4000)
    assert excerpt.matched and dish in excerpt.text and '"Kohlrabi"' in excerpt.absent
    assert "Pear tart" not in excerpt.text


def test_only_the_passage_holding_a_korean_substring_is_shown_on_a_fitting_page() -> None:
    page = "- 예약 안내\n\n- 매표소\n\n- 지도\n\n- 열차시간표\n\n- 공지"
    excerpt = select(page, "서울역 첫차 시간표", 3000)
    assert excerpt.matched and "열차시간표" in excerpt.text and "예약 안내" not in excerpt.text


@pytest.mark.parametrize(
    ("amount", "digits"),
    [("12.50", "1250"), ("12,50", "1250"), ("1,699.50", "169950"), ("1.699,50", "169950")],
)
def test_decimal_amounts_match_plain_digits_without_joining_columns(
    amount: str, digits: str
) -> None:
    for query, printed in [(amount, amount), (amount, digits), (digits, amount)]:
        line = f"The posted amount is {printed}."
        result = select(_page(line), query, 240)
        assert result.matched and not result.absent and line in result.text
    for near in ("v12.50.4", "12.50-rc.1", "Separately 12 | 50 and 1,699 | 50", "1,699.501"):
        result = select(_page(near), digits, 240)
        assert not result.matched and digits in result.absent


def test_a_german_stem_preserves_the_matched_heading_and_its_hours() -> None:
    page = (
        "# Bibliothek\n\n## Angebote\n\nUnser Programm.\n\n## Öffnungszeiten\n\n"
        "Mo bis Fr 8.00 bis 16.00 Uhr.\n\n[Sonder- und Feiertagsöffnungszeiten](/zeiten)"
        "\n\n## Anfahrt\n\nDie Bushaltestelle liegt gegenüber."
    )
    excerpt = select(page, "Öffnungszeiten Feiertage", 3000)
    assert "Mo bis Fr" in excerpt.text and "Feiertagsöffnungszeiten" in excerpt.text
    assert "Bushaltestelle" not in excerpt.text and not excerpt.absent


def test_line_number_before_a_hyphenated_name_is_present() -> None:
    page = "## Linha 1-Verde\n\nO horário começa às oito."
    result = select(page, "Linha 1 Verde primeira viagem horário", 800)
    assert '"1"' not in result.absent and '"primeira", "viagem"' in result.absent
