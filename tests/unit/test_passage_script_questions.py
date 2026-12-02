from hearth.passages import select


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
