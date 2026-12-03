"""The evidence header reports a lexical miss only in the passages actually shown."""

import pytest

from hearth.answers.evidence.compose import render
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "What is the gasket torque?"
URL = "https://example.org/gasket/torque"


@pytest.mark.parametrize("named", [True, False])
def test_report_separate_mentions_without_counting_source_labels_or_link_targets(
    named: bool,
) -> None:
    snippets = ("Gasket torque is 10 Nm.", "")
    results = tuple(
        SearchResult(title="Gasket torque", url=f"{URL}/{i}", snippet=snippet)
        for i, snippet in enumerate(snippets)
    )
    response = SearchResponse(query=QUESTION, results=results)
    docs = (
        page(
            results[0].url,
            text="The gasket uses red rubber. [See manual](https://example.org/torque).",
        ),
        page(results[1].url, text="The torque of the axle depends on the wheel diameter."),
    )
    output = render(response, docs, QUESTION, 1000, named=named)
    assert len(output) <= 1000
    assert "No passage shown" in output.partition("--- evidence")[0]
    assert "red rubber" in output
    good = page(results[0].url, text="## Gasket\n\nThe required torque is 10 Nm.")
    assert "No passage shown" not in render(response, (good, docs[1]), QUESTION, 1000, named=named)


def test_notice_checks_the_visible_excerpt_and_keeps_the_hard_limit() -> None:
    response = SearchResponse(query=QUESTION, results=(SearchResult(title="Field notes", url=URL),))
    detail = "Fibre board and glue. " * 18
    body = "\n\n".join(f"## Part {i}\n\nThe gasket fits. {detail}" for i in range(20))
    output = render(response, (page(URL, text=body),), QUESTION, 1050, named=True)
    assert len(output) <= 1050 and "No passage shown" in output.partition("--- evidence")[0]
    assert "page words omitted" in output


@pytest.mark.parametrize(
    "markdown",
    [
        "A gasket with " + "four bearings. " * 85 + "needs an installation torque of 35 Nm.",
        "## Gasket torque\n\n## Valve\n\nA different section.",
    ],
)
def test_match_in_one_visible_paragraph_or_heading_is_never_reported_missing(markdown: str) -> None:
    response = SearchResponse(query=QUESTION, results=(SearchResult(title="Manual", url=URL),))
    output = render(response, (page(URL, text=markdown),), QUESTION, 5800, named=True)
    assert markdown in output and "No passage shown" not in output


@pytest.mark.parametrize(
    ("question", "markdown", "matches"),
    [
        (
            "気象庁の「猛暑日」は日最高気温が何度以上の日ですか (Give the official source.)",
            "## 猛暑日\n\n最高気温が35度以上の日。",
            True,
        ),
        ("銀灣有多深?", "# 银湾\n\n银湾是一个湖。水深九米。", True),
        ("운하의 수심은 얼마인가요?", "운하 수심은 아홉 미터다.", True),
        ("料亭はどこですか", "[料金表](https://example.org/料亭)", False),
        ("銀灣有多深?", "# 青河\n\n廣場中央有一口井。", False),
        ("票价是多少?", "站台高度是多少?", False),
        ("灯塔 供电时间是多少?", "灯塔建在山上。\n\n供电时间是八小时。", False),
        ("운하의 수심은 얼마인가요?", "수문 공사 안내.", False),
        ("東京駅XQ77はどこですか?", "東京駅には1770系の電車が来る。", False),
        ("気象庁の「猛暑日」は日最高気温が何度以上の日ですか", "平年の最高気温。", False),
        ("東京駅 ABC-7はどこですか?", "東京駅にあります。", False),
        ("서울역 부산역 시간표는 어디에 있나요?", "서울역 근처 카페.", False),
        ("東京駅はどこですか?", "観光窓口はどこ?", False),
        (
            "気象庁の『猛暑日』は何度以上ですか [Answer in one sentence.]",
            "猛暑日は35度以上。",
            True,
        ),
        (
            "서울역 부산역 시간표는 어디에 있나요?",
            "서울역 부산역 시간표는 오전 9시부터입니다.",
            True,
        ),
        ("北京大学", "北京天气晴朗。", False),
    ],
)
def test_script_notice_checks_the_displayed_passage(
    question: str, markdown: str, matches: bool
) -> None:
    response = SearchResponse(query=question, results=(SearchResult(title=question, url=URL),))
    output = render(response, (page(URL, text=markdown),), question, 1000, named=True)
    assert "1 page read" in output
    assert ("No passage shown" not in output.partition("--- evidence")[0]) == matches
