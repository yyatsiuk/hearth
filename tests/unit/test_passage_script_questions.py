from hearth.passage_history import History, remember
from hearth.passages import select, selection


def test_a_heading_inside_a_question_keeps_its_answer_and_fills_remaining_room() -> None:
    page = (
        "# 船\n\n## 燃料\n\n燃料番号は七です。\n\n"
        "## 巡航速度\n\n毎時四十二キロ。\n\n## 桟橋\n\n巡航速度は天候による。"
    )
    result = select(page, "巡航速度は何キロですか", 180)
    assert result.matched and not result.absent
    assert "毎時四十二キロ。" in result.text and "巡航速度は天候による。" in result.text


def test_longest_contiguous_shared_run_wins_over_repeated_pairs() -> None:
    page = (
        "# 车辆\n\n## 零件\n\n营运营运速度速度都是索引词。\n\n"
        "## 记录\n\n列车最高营运速度达到三百公里。\n\n## 附注\n\n" + "后记。 " * 90
    )
    assert "达到三百公里" in select(page, "最高营运速度是多少", 50).text


def test_attached_particles_and_link_destinations() -> None:
    page = (
        "# 도시\n\n## 호수\n\n면적 28 km²\n\n## 산\n\n[지도](/높이는얼마인가요)\n\n" + "산길. " * 90
    )
    answer = select(page, "호수의 면적은", 85)
    assert "28 km²" in answer.text and not answer.absent
    assert not select(page, "높이는얼마인가요?", 85).matched
    assert not select(page, '"호수의"', 85).matched


def test_partial_heading_credits_its_body_but_one_shared_character_does_not() -> None:
    page = "# 市役所\n\n## 入館料金表\n\n大人八百円。\n\n## 別館\n\n" + "別紙。 " * 60
    assert "大人八百円" in select(page, "料金はいくらですか", 70).text
    assert not select(page, "料亭はどこですか", 70).matched


def test_partial_runs_do_not_replace_names_or_embedded_identifiers() -> None:
    assert not select("北京天气晴朗。", "北京大学", 400).matched
    result = select(
        "# 資料\n\n## 東京駅\n\nこの路線には1770系車両がある。", "東京駅XQ77はどこですか?", 400
    )
    assert result.matched and '"XQ77"' in result.absent


def test_oversized_shared_run_reports_its_budget() -> None:
    result = select("# 程序\n\n" + "速度数据" * 700, "速度はどのくらいですか?", 500)
    assert result.matched and "速度数据" in result.text and result.budget_limited
    assert 0 < len(result.text) <= 500


def test_shared_run_keeps_a_worked_example_that_still_fits() -> None:
    page = (
        "# Manual\n\n## Examples\n\nOrbit 容器支持排序操作。\n\nHow it works.\n\n"
        "```txt\napply(serial=27)\n```\n\n## More\n\n" + "background " * 60
    )
    assert "apply(serial=27)" in select(page, "Orbit 容器如何排序\uff1f", 240).text


def test_section_frequency_separates_the_question_from_the_page_subject() -> None:
    page = (
        "# 青河\n\n## 古代\n\n青河曾經改道。\n\n## 動物\n\n青河常有水鳥。\n\n"
        "## 測量\n\n記錄的[全長](/length)為八百公里。\n\n## 橋梁\n\n青河上有石橋。\n\n"
        "## 新聞\n\n青河正在整治。\n\n" + "背景。 " * 500
    )
    for budget in (70, 400):
        answer = select(page, "青河的全長是多少", budget)
        assert "八百公里" in answer.text
        assert "水鳥" not in answer.text and "石橋" not in answer.text


def test_paragraphs_in_one_section_do_not_make_a_run_common_across_sections() -> None:
    page = (
        "# 工程\n\n## 塔\n\n"
        + "\n\n".join(f"配重記錄 {n}。" for n in range(15))
        + "\n\n## 橋\n\n橋有三孔。\n\n## 路\n\n路況暢通。\n\n"
        + "背景。 " * 200
    )
    assert "配重記錄" in select(page, "配重是多少", 90).text


def test_bare_subject_keeps_its_definition_with_a_tight_budget() -> None:
    page = (
        "# 玉星\n\n圖片及注釋。\n\n**玉星**是一顆藍色行星。"
        + "下面是更多資料。" * 25
        + "\n\n## 古代\n\n玉星古稱玉盤。\n\n## 傳說\n\n玉星出現在神話裡。"
    )
    assert "**玉星**是一顆藍色行星。" in select(page, "玉星", 75).text


def test_a_spaced_topic_or_its_possessive_does_not_win_back_ordinary_matches() -> None:
    page = (
        "# 青河\n\n## 名稱\n\n青河的古名是玉帶。\n\n## 動物\n\n青河常有水鳥。\n\n"
        "## 測量\n\n河道全長為八百公里。\n\n## 橋梁\n\n青河上有石橋。\n\n" + "後記。 " * 200
    )
    for query in ("青河的全長是多少", "青河 全長是多少"):
        result = select(page, query, 52)
        assert "八百公里" in result.text and "玉帶" not in result.text
    assert "水鳥" not in select(page, "青河 全長是多少", 400).text
    assert not select(page, "青河 污染是多少", 100).matched


def test_unique_named_section_still_owns_an_answer_despite_frequent_mentions() -> None:
    page = (
        "# 船\n\n## 巡航速度\n\n毎時四十二キロ。\n\n## 参考\n\n巡航速度のみ記載した。\n\n"
        "## 桟橋\n\n巡航速度を確認。\n\n" + "後記。 " * 90
    )
    result = select(page, "巡航速度は何ですか", 75)
    assert result.matched and "毎時四十二キロ。" in result.text


def test_plain_definition_and_its_unseen_continuation() -> None:
    page = (
        "# 玉星\n\n注釋。\n\n玉星是一顆藍色行星。"
        + "更多資料。" * 60
        + "\n\n## 古代\n\n玉星古稱玉盤。\n\n## 傳說\n\n玉星出現在神話裡。"
    )
    first = selection(page, "玉星", 75)
    assert "玉星是一顆藍色行星。" in first.excerpt.text
    history: History = {}
    remember(history, first.visible, "first")
    later = selection(page, "更多資料", 1000, seen=history)
    assert "更多資料" in later.excerpt.text and "玉星是一顆藍色行星。" not in later.excerpt.text


def test_common_partial_heading_does_not_reinstate_an_unrelated_opening() -> None:
    page = (
        "# 導覽\n\n## 青河古代\n\n一段歷史。\n\n## 青河動物\n\n水鳥。\n\n"
        "## 青河地圖\n\n道路圖。\n\n## 測量\n\n河道全長為八百公里。\n\n" + "後記。 " * 120
    )
    assert not select(page, "青河 污染是多少", 100).matched
    result = select(page, "青河 全長是多少", 400)
    assert "八百公里" in result.text and "一段歷史" not in result.text


def test_heading_repeating_the_document_topic_does_not_beat_the_detail() -> None:
    page = (
        "# 青河\n\n## 青河\n\n青河曾經改道。\n\n## 水鳥\n\n青河燕鷗。\n\n"
        "## 測量\n\n河道全長為八百公里。\n\n## 橋梁\n\n青河石橋。\n\n" + "後記。 " * 60
    )
    assert "八百公里" in select(page, "青河的全長是多少", 45).text


def test_sentence_boundary_does_not_credit_an_unseen_latin_identifier() -> None:
    page = "# 玉星\n\n玉星是行星。NASA公布了軌道。" + "資料。" * 80
    first = selection(page, "玉星", 70)
    history: History = {}
    remember(history, first.visible, "first")
    later = selection(page, "NASA", 1000, seen=history)
    assert "玉星是行星。" in first.excerpt.text
    assert ("NASA" in first.excerpt.text) != ("NASA" in later.excerpt.text)


def test_bare_subject_keeps_the_start_of_an_indivisible_definition() -> None:
    page = "# 青河\n\n青河源於高原" + "流經盆地" * 80 + "\n\n## 交通\n\n青河有渡輪。"
    answer = select(page, "青河", 65)
    assert "青河源於高原" in answer.text and len(answer.text) <= 65
