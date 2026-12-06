"""An article's measured field competes with older readings of the same property."""

import pytest

from hearth.answers.passages.history import History, remember
from hearth.answers.passages.select import select, selection

CURRENT = (
    "# 银流\n\n| 参数 | 读数 |\n| --- | --- |\n| 流速 | 2,123.4節 |\n| 直径 | 17米 |\n\n"
    "**银流**是一种气流。流速2123.4節。\n\n"
    "## 早期记录\n\n旧图所示流速数值是57節。\n\n## 附注\n\n流速計量程是80節。"
)
BRIDGE = (
    "# 水路橋\n\n| 諸元 | 値 |\n| --- | --- |\n| 幅広さ | 37 m |\n| 支間 | 91 m |\n\n"
    "**水路橋**の幅広さは37 mである。\n\n"
    "## 旧橋の図面\n\n1901年の図面では幅広さは9メートルか10メートルである。\n\n"
    "## 比較\n\n隣の橋の幅広さは八メートルである。"
)


def test_mixed_script_field_beats_an_old_measurement_in_the_query_units() -> None:
    excerpt = select(BRIDGE, "幅広さは何メートルか", 60)

    assert "| 諸元 | 値 |\n| --- | --- |\n| 幅広さ | 37 m |" in excerpt.text
    assert "1901" not in excerpt.text


def test_the_complete_measurement_field_owns_its_value_without_repetition_in_the_lead() -> None:
    page = BRIDGE.replace("**水路橋**の幅広さは37 mである。", "**水路橋**は川に架かる橋である。")
    excerpt = select(page, "幅広さは何メートルか", 60)

    assert "| 幅広さ | 37 m |" in excerpt.text and "1901" not in excerpt.text


def test_the_defining_clause_fills_the_measurement_slot_without_an_infobox() -> None:
    page = "# 水路橋\n\n" + BRIDGE.split("\n\n", 2)[2]
    excerpt = select(page, "幅広さは何メートルか", 60)

    assert "幅広さは37 m" in excerpt.text and "1901" not in excerpt.text


def test_abbreviated_field_and_its_unit_identify_the_current_reading() -> None:
    excerpt = select(CURRENT, "流速数值是多少節", 60)

    assert "| 参数 | 读数 |\n| --- | --- |\n| 流速 | 2,123.4節 |" in excerpt.text
    assert "57節" not in excerpt.text


@pytest.mark.parametrize("subject", ["", "银流的"])
def test_instrument_range_is_a_separate_property_with_the_same_prefix_and_unit(
    subject: str,
) -> None:
    page = CURRENT.replace("流速計量程是80節", subject + "流速計量程是80節")
    excerpt = select(page, "流速計量程是多少節", 60)

    assert "流速計量程是80節" in excerpt.text
    assert "2,123.4節" not in excerpt.text


@pytest.mark.parametrize(
    "other", ["银流旧图所示流速数值是57節", "灰流的流速数值是57節", "银流的流速数值是57節/分"]
)
def test_a_different_owner_epoch_or_unit_leaves_the_current_measurement_in_place(
    other: str,
) -> None:
    page = CURRENT.replace("旧图所示流速数值是57節", other)
    excerpt = select(page, "流速数值是多少節", 60)

    assert "| 流速 | 2,123.4節 |" in excerpt.text and "57節" not in excerpt.text


@pytest.mark.parametrize("lead", ["流速2123.5節", "流速2123.4米", "读数2123.4節"])
def test_an_abbreviation_needs_the_same_field_amount_and_unit_in_the_lead(lead: str) -> None:
    excerpt = select(CURRENT.replace("流速2123.4節", lead), "流速数值是多少節", 60)

    assert "57節" in excerpt.text and "2,123.4節" not in excerpt.text


def test_a_shortened_label_needs_the_question_to_name_its_printed_unit() -> None:
    excerpt = select(CURRENT, "流速数值是多少米", 60)

    assert "2,123.4節" not in excerpt.text


def test_an_explanation_outranks_the_measurement_for_a_why_question() -> None:
    reason = "幅広さはなぜ変わったのか。橋の両側に歩道を加えたためである。"
    excerpt = select(f"{BRIDGE}\n\n## 改修\n\n{reason}", "幅広さはなぜ変わったのか", 60)

    assert reason in excerpt.text and "37 m" not in excerpt.text


@pytest.mark.parametrize(
    ("query", "answer"),
    [
        (
            "幅広さは何故変わったのか",
            "幅広さは何故変わったのか。橋の両側に歩道を加えたためである。",
        ),
        ("幅広さは何を意味するのか", "ここでいう幅広さの意味は両岸を結ぶ歩道の総幅である。"),
    ],
)
def test_a_what_question_needs_measurement_evidence_to_promote_a_number(
    query: str, answer: str
) -> None:
    excerpt = select(f"{BRIDGE}\n\n## 改修\n\n{answer}", query, 60)

    assert answer in excerpt.text and "37 m" not in excerpt.text


def test_a_repeated_question_leaves_the_previously_shown_measurement_out() -> None:
    query = "流速数值是多少節"
    history: History = {}
    first = selection(CURRENT, query, 60)
    remember(history, first.visible, "first")
    again = selection(CURRENT, query, 70, seen=history)

    assert "| 流速 | 2,123.4節 |" in first.excerpt.text
    assert "| 流速 | 2,123.4節 |" not in again.excerpt.text
    assert "first" in again.earlier
