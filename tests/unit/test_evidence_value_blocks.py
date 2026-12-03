"""Evidence keeps the context of requested values at the point where it selects its quote."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.section import section_quote
from hearth.answers.evidence.value_blocks import requested_fields
from hearth.answers.passages.blocks import blocks
from hearth.models import SearchResponse, SearchResult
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


@pytest.mark.parametrize(
    "navigation",
    [
        "## Appendix A. Index\n\n**Delivery**\n\n***[Section 4.2](https://example.org/guide#wire)***",
        "## Table of Contents\n\n### Delivery\n\n4.2",
        "## Cross-references\n\n**Delivery**\n\n[Wire v2](#wire), [Legacy v1](#old)",
        "## Contents\n\nDelivery\n\n[2](#wire)",
        "## Finding a topic\n\n**Delivery**\n\nSee §§ 4.2, 5.1",
        "## By topic\n\n**Delivery**\n\n4.2 Wire format\n\n**Storage**\n\n5.1 Disk format",
        "## Topics\n\nDelivery:\n\n[Section 4.2](#wire)\n\nStorage:\n\n[Section 5.1](#disk)",
    ],
)
def test_navigation_entries_do_not_reserve_the_field_quote(navigation: str) -> None:
    reading = (
        "# Manual\n\n## 4.2 Wire format\n\nDelivery uses a signed envelope."
        "\n\n## 5.1 Disk format\n\nRecords are immutable.\n\n" + navigation
    )
    question = "Manual delivery format"
    assert not requested_fields(blocks(reading, 500), question, 500)
    field = "**Delivery:**\n\n2 business days"
    with_field = reading.replace("# Manual\n\n", f"# Manual\n\n{field}\n\n")
    selected = requested_fields(blocks(with_field, 500), question, 500)
    assert [block.text for block in selected] == [field]


@pytest.mark.parametrize(
    ("label", "value"), [("Status", "Proposed Standard"), ("Published", "June 2022")]
)
def test_a_label_keeps_its_value_even_when_the_manual_also_has_an_index(
    label: str,
    value: str,
) -> None:
    text = (
        f"# Bulletin\n\n**{label}:**\n\n{value}\n\n"
        f"## Index\n\n**{label}**\n\n[Section 4.2](https://example.org/guide#summary)"
    )
    selected = requested_fields(blocks(text, 500), f"What is the {label}?", 500)
    assert [block.text for block in selected] == [f"**{label}:**\n\n{value}"]


@pytest.mark.parametrize(("first", "second"), [("4.2", "5.1"), ("4.2, 5.1", "5.1, 4.2")])
def test_unheaded_locator_list_can_refer_to_just_the_numbers_of_sections(
    first: str, second: str
) -> None:
    doc = (
        "# Guide\n\n## 4.2 Delivery\n\nSigned messages arrive here."
        "\n\n## 5.1 Storage\n\nThese records are immutable."
        f"\n\n## Look up a topic\n\nCarriers\n\n{first}\n\nRecords\n\n{second}"
    )
    assert not requested_fields(blocks(doc, 500), "Which carriers deliver messages?", 500)


@pytest.mark.parametrize(
    ("heading", "label", "value", "question"),
    [
        ("Contents", "**Year:**", "2022", "What is the year?"),
        ("Index", "Phone", "123-555-0123", "What is the phone?"),
        ("Table of Contents", "Price", "50", "What is the price?"),
    ],
)
def test_a_navigation_heading_can_also_contain_real_metadata(
    heading: str, label: str, value: str, question: str
) -> None:
    field = f"{label}\n\n{value}"
    text = f"# Report\n\n## {heading}\n\n{field}"
    selected = requested_fields(blocks(text, 500), question, 500)
    assert [block.text for block in selected] == [field]


@pytest.mark.parametrize("punctuation", ["", "."])
def test_neighboring_counts_can_coincide_with_section_numbers(punctuation: str) -> None:
    text = (
        f"# Manual\n\n## 1{punctuation} Overview\n\nIntro.\n\n## 2{punctuation} Limits"
        "\n\n## Configuration\n\nThreads\n\n1\n\nWorkers\n\n2"
    )
    for label, count in [("Threads", 1), ("Workers", 2)]:
        result = requested_fields(blocks(text, 500), f"How many {label.lower()}?", 500)
        assert [block.text for block in result] == [f"{label}\n\n{count}"]


def test_textual_field_does_not_displace_the_section_named_by_the_question() -> None:
    address = "10 King Street. Open weekdays 9 to 5."
    text = (
        "# Office\n\n**Address:**\n\nSee the printed board"
        f"\n\n## Address\n\nVisit us here.\n\n{address}"
    )
    question = "What is the address?"
    quote = section_quote(blocks(text, 500), question, 500, field_room=500)
    assert address in "\n".join(block.text for block in quote)
    assert address in _reply(text, question)


def test_an_explicit_section_citation_can_be_a_real_field_value() -> None:
    text = "# Contract\n\n**Governing clause:**\n\nSection 12\n\n**Notice clause:**\n\nSection 14"
    selected = requested_fields(blocks(text, 500), "What is the governing clause?", 500)
    assert selected and selected[0].text.endswith("Section 12")


@pytest.mark.parametrize("caption", ["Read chapter", "Open chapter"])
def test_chapter_links_do_not_displace_the_status_field(caption: str) -> None:
    text = (
        "# Manual\n\n**Status:**\n\nProposed Standard\n\n## Browse topics"
        f"\n\nStatus\n\n[{caption}](https://example.org/chapter4)"
        f"\n\nStorage\n\n[{caption}](https://example.org/chapter7)"
    )
    selected = requested_fields(blocks(text, 500), "What is the status?", 500)
    assert [block.text for block in selected] == ["**Status:**\n\nProposed Standard"]


@pytest.mark.parametrize("caption", ["details", "48219"])
def test_order_link_can_carry_the_number_in_its_url_or_caption(caption: str) -> None:
    field = f"Order\n\n[{caption}](https://example.org/orders/48219)"
    question = "What is the order number?"
    selected = requested_fields(blocks(field, 500), question, 500)
    assert [block.text for block in selected] == [field]
    # Evidence preserves the full link in an indented record.
    assert "48219" in _reply("# Store\n\n" + field.replace("\n\n", "\n\n    "), question)


def test_a_contents_page_can_list_linked_record_numbers() -> None:
    order = "**Order:**\n\n[48219](https://example.org/orders/48219)"
    text = (
        f"# Contents\n\n## Order details\n\n{order}"
        "\n\n**Invoice:**\n\n[3258](https://example.org/invoices/3258)"
    )
    selected = requested_fields(blocks(text, 500), "What is the order number?", 500)
    assert [block.text for block in selected] == [order]
