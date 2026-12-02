"""Content words embedded in a CJK question can identify a heading or a paragraph."""

import pytest

from hearth.caller import Surface, replying
from hearth.document_output import render_document
from hearth.passage_blocks import blocks
from hearth.passage_page_map import page_map
from hearth.passage_sentences import prose_parts
from hearth.passages import select
from tests.support.fake_engine import page as document


def test_a_heading_inside_a_longer_question_identifies_the_facts_below_it() -> None:
    page = "# 車両\n\n## 検査\n\n" + "他の資料を参照してください。" * 90
    page += "\n\n## 最大荷重\n\n[編集](#edit)\n\nこの機種では二百キログラムです。"
    answer = select(page, "この装置の最大荷重について教えてもらえますか\uff1f", 1800)
    assert "二百キログラム" in answer.text and "他の資料" not in answer.text
    assert not answer.absent and answer.matched


def test_one_shared_character_cannot_turn_a_question_into_a_match() -> None:
    page = "# 品物\n\n## 工房\n\n" + "はたを操る。" * 270 + "\n\n## 全景\n\n素晴らしい。"
    assert not select(page, "最高温度は何度ですか\uff1f", 1600).matched


def test_map_skips_link_only_edit_lines_and_keeps_prose_link_labels() -> None:
    page = (
        "# Notes\n\n## First\n\n[編集](#edit)\nRead [this](#detail) first.\n\n"
        "## Second\n\n[Other](#second)"
    )
    text = page_map(blocks(page, 1000), 1000)
    assert "Read [this](#detail) first." in text and "編集" not in text and "Other" not in text


def test_separate_shared_phrases_can_find_two_parts_in_chinese_prose() -> None:
    page = "# 工藝手冊\n\n## 行程\n\n" + "展覽在後天舉行。" * 110
    page += "\n\n## 出廠\n\n製造地點為山城東區。\n\n## 保存\n\n包裝上的儲藏溫度是十二度。"
    answer = select(page, "請問這款材料的製造地和儲藏溫度如何判斷", 1500)
    assert "山城東區" in answer.text and "十二度" in answer.text
    assert "展覽" not in answer.text and not answer.absent


def test_quoted_korean_name_must_be_printed_as_a_whole() -> None:
    page = "# 문서\n\n## 참고\n\n" + "서로 다른 그림입니다. " * 130
    page += "\n\n## 좌석\n\n좌석 번호는 표에 표시됩니다."
    answer = select(page, '"좌석배치"는 어디에서 확인할 수 있나요?', 1500)
    assert '"좌석배치"' in answer.absent


def test_person_question_includes_the_named_subjects_opening() -> None:
    page = "# 翡翠劇場\n\n賴雲建造了翡翠劇場。\n\n## 建築\n\n拱門的靈感來自海浪。"
    page += "\n\n## 活動\n\n" + "影片將於週末播出。" * 100
    answer = select(page, "翡翠劇場是誰建造的\uff0c拱門的靈感來自哪裡\uff1f", 1500)
    assert "賴雲" in answer.text and "海浪" in answer.text and "週末" not in answer.text


@pytest.mark.parametrize("source", ["mcp", "cli"])
def test_missing_question_reports_one_outcome_and_one_outline_command(source: Surface) -> None:
    text = (
        "# 工房\n\n## 作業場\n\n[編集](#edit)\n\n"
        + "糸から布を作る。" * 150
        + "\n\n## 外観\n\n赤い屋根。"
    )
    with replying(source, "scrape"):
        answer = render_document(
            document("https://example.org/loom", text=text), query="平均気温は何度ですか\uff1f"
        )
    assert answer.count("Nothing matched") == 1 and "No passage matched well" not in answer
    assert answer.count("hearth outline URL" if source == "cli" else "outline(url)") == 1
    assert "[編集]" not in answer


def test_long_unspaced_paragraph_can_quote_the_answer_without_cutting_its_link() -> None:
    text = "# 連絡事項\n\n## 依頼\n\n" + "見本は別館で保管しています。" * 140
    link = "[名簿。改訂版](https://example.org/roster)"
    text += (
        f"担当部署は計測室です。連絡先は{link}で調べられます。" + "回答に時間がかかります。" * 150
    )
    answer = select(text, "担当部署と連絡先を教えてください。", 400)
    assert "計測室" in answer.text and link in answer.text and len(answer.text) <= 400


def test_sentence_end_inside_bracketed_reference_remains_indivisible() -> None:
    link = "[文面です。別の文です。](https://example.org/doc)"
    pieces = [part for _, part in prose_parts("開館。閉館。" + link + "続けます。", 12)]
    assert any(link in part for part in pieces)


def test_short_page_stays_whole_and_reports_a_real_heading_match() -> None:
    text = "# 貸出品\n\n受付はホールです。\n\n## 貸出期限\n\n引き渡し日から十四日です。"
    answer = select(text, "貸出期限は何日ですか", 1000)
    assert answer.matched and not answer.weak and answer.text == text
    unrelated = select(text, "水温は何度ですか", 1000)
    assert not unrelated.matched and unrelated.text == text


def test_named_quantity_prefers_the_statement_and_keeps_a_competing_measurement() -> None:
    text = "# 貯水設備\n\n## 総則\n\n" + "点検を続けています。" * 120
    text += (
        "\n\n## 定格容量\n\n設計時の定格容量450 Lを目安に製造されました。"
        "\n\n交換後の定格容量は820 Lです。"
        "\n\n本体の質量は390 kgです。"
    )
    answer = select(text, "定格容量は何Lですか", 1500)
    assert "820 L" in answer.text and "450 L" in answer.text
    assert "390 kg" not in answer.text
    # If both paragraphs do not fit, preserve the direct statement of the property.
    compact = select(text, "定格容量は何Lですか", 45)
    assert "820 L" in compact.text and "450 L" not in compact.text
