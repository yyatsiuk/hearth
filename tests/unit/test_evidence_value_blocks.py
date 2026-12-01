"""Evidence keeps the context of requested values at the point where it selects its quote."""

import pytest

from hearth.evidence import render
from hearth.evidence_value_blocks import requested_fields
from hearth.models import SearchResponse, SearchResult
from hearth.passage_blocks import blocks
from tests.support.fake_engine import page


def _reply(text: str, question: str, budget: int = 1300) -> str:
    # A searched result has a listing, so the evidence selector compares page passages.
    url = "https://example.org/guide"
    listing = SearchResult(url=url, title="Guide", snippet=question)
    result = render(
        SearchResponse(query=question, results=(listing,)),
        (page(url, text=text),),
        question,
        budget,
    )
    assert len(result) <= budget
    return result


def test_fee_lists_keep_their_separate_conditions() -> None:
    outside = "If applying from outside the area, the fee is:"
    inside = "If extending your permit inside the area, the fee is:"
    first = f"{outside}\n\n- 2 years £40\n\n- 4 years £65"
    second = f"{inside}\n\n- 2 years £55\n\n- 4 years £70"
    result = _reply(
        f"# Permits\n\n## Fees\n\n{first}\n\n{second}", "permit fee outside the area 2 years"
    )
    assert first in result and second in result


def test_requested_contact_fields_hold_their_values() -> None:
    telephone = "０３-１２３４-５６７８"  # noqa: RUF001 - digits as printed
    street = "２番３号 花通り"
    fields = f"住所\n\n{street}\n\n電話\n\n{telephone}"
    text = f"# 青空支店\n\n{fields}\n\n## お知らせ\n\n青空支店 住所 電話 青空支店"
    assert fields in _reply(text, "青空支店 住所 電話")


def test_hours_keep_service_times_and_the_related_link() -> None:
    schedule = (
        "**Öffnungszeiten:**\nDi 8.30 \u2013 17.00 Uhr"
        "\n\n**Servicezeiten:**\nDi 10.00 \u2013 14.00 Uhr"
    )
    link = "[Feiertagsöffnungszeiten](https://example.org/calendar)"
    text = (
        f"# Lesesaal\n\n## Öffnungszeiten\n\n{schedule}\n\n{link}"
        "\n\n## Nachrichten\n\nLesesaal Feiertage"
    )
    assert f"{schedule}\n\n{link}" in _reply(text, "Lesesaal Öffnungszeiten Feiertage")


def test_price_row_names_the_requested_item_and_keeps_its_columns() -> None:
    table = "| 品名 | 改定前 | 改定後 |\n| --- | --- | --- |\n| 蒼麺 | ７８０円 | ８９０円 |"
    text = f"# 山店\n\n山店の蒼麺、価格変更のお知らせ。\n\n## 価格変更一覧\n\n{table}"
    assert table in _reply(text, "山店 蒼麺 価格")


def test_field_under_a_different_named_branch_is_not_reserved() -> None:
    text = (
        "# Directory\n\n## Cedar Branch\n\nContact details pending."
        "\n\n## Pine Branch\n\nPhone\n\n123-555-0123"
    )
    assert not requested_fields(blocks(text, 300), "Cedar Branch phone", 300)


def test_a_field_label_must_be_a_word_of_the_question() -> None:
    assert not requested_fields(blocks("Age\n\n32", 300), "package guide", 300)


def test_fee_list_under_a_named_field_uses_the_original_qualifier_in_any_script() -> None:
    first = "島内の方：\n\n- 一日 200円\n\n- 二日 300円"  # noqa: RUF001
    second = "島外の方：\n\n- 一日 400円\n\n- 二日 600円"  # noqa: RUF001
    result = _reply(f"# 入園\n\n## 料金\n\n{first}\n\n{second}", "入園 料金 一日")
    assert first in result and second in result


@pytest.mark.parametrize(
    ("subject", "label", "date"),
    [
        ("Μουσείο", "Ημερομηνία", "12 Ιουνίου 2028"),
        ("المعرض", "تاريخ الافتتاح", "١٢ يونيو ٢٠٢٨"),
        ("전시관", "개관일", "2028년 6월 12일"),
    ],
)
def test_named_date_heading_keeps_the_date_as_printed(subject: str, label: str, date: str) -> None:
    reading = f"# {subject}\n\n## {label}\n\n{date}"
    reply = _reply(reading, f"{subject} {label}")
    assert f"## {label}\n\n{date}" in reply


def test_single_address_without_a_house_number_stays_with_its_label() -> None:
    text = "# Biblioteca do Parque\n\nEndereço\n\nLargo das Palmeiras"
    query = "Biblioteca do Parque endereço"
    selected = requested_fields(blocks(text, 300), query, 300)
    assert selected and "Endereço\n\nLargo das Palmeiras" in selected[0].text


def test_written_clock_ranges_keep_the_other_opening_and_holiday_link() -> None:
    times = "**開館時間:**\n月曜 午前九時から午後五時\n\n**受付:**\n月曜 午前十時から午後三時"
    link = "[祝日の開館時間](https://example.org/calendar)"
    result = _reply(f"# 桜分館\n\n## 開館時間\n\n{times}\n\n{link}", "桜分館 開館時間 祝日")
    assert f"{times}\n\n{link}" in result


def test_a_tight_budget_never_shows_a_fee_row_without_its_condition() -> None:
    condition = "When renewing from outside the region the renewal fees for this year are:"
    rows = "- Annual pass £55\n\n- Two-year pass £90\n\n- Five-year pass £160"
    text = f"# Permit\n\n## Renewal fees\n\n{condition}\n\n{rows}"
    for budget in (280, 340, 440, 550):
        result = _reply(text, "permit renewal fee annual pass", budget)
        assert "£55" not in result or condition in result
        assert condition not in result or "£" in result
