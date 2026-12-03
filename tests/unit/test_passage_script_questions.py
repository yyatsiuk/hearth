from hearth.answers.passages.history import History, remember
from hearth.answers.passages.select import select, selection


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


def test_measurement_under_another_name_keeps_the_lead_and_only_the_first_box() -> None:
    page = (
        "# 青川湖\n\n[ ] 8种语言\n\n"
        "| 青川湖 | 青川湖 |\n| --- | --- |\n| 岸線 | 42公里 |\n| 水面 | 17公頃 |\n\n"
        "**青川湖**的水面距海平面八十米。\n\n"
        "| 遊覽 | 遊覽 |\n| --- | --- |\n| 時刻 | 上午九點 |\n\n"
        "## 航運\n\n青川湖曾有一艘小船。\n\n## 規劃\n\n高度的測量方法仍未統一。\n\n"
        "## 設施\n\n青川湖有一座碼頭。\n\n" + "參考資料。 " * 180
    )
    answer = select(page, "青川湖的高度是多少\uff1f", 195)
    assert "八十米" in answer.text and "42公里" in answer.text
    assert "測量方法" in answer.text
    assert "上午九點" not in answer.text and "小船" not in answer.text
    short = page.replace("**青川湖**的水面距海平面八十米。", "青川湖的水面距海平面八十米")
    short = short.replace("| 水面 | 17公頃 |\n", "")
    short = short.replace("[ ] 8种语言", "[青川湖旅遊導覽](/guide)")
    answer = select(short, "青川湖的高度是多少", 195)
    assert "八十米" in answer.text and "42公里" in answer.text


def test_only_common_overlap_can_reach_the_box_without_naming_the_subject() -> None:
    page = (
        "# 青橋\n\n| 架橋諸元 | 値 |\n| --- | --- |\n| 桁幅 | 37 m |\n| 支間 | 80 m |\n\n"
        "**青橋**は港の歩道橋。\n\n## 創設\n\n橋の来歴。\n\n"
        "## 周辺\n\n橋の近所。\n\n## 夜景\n\n橋の照明。\n\n" + "付録。 " * 120
    )
    answer = select(page, "橋の横幅は\uff1f", 150)
    assert answer.matched and "37 m" in answer.text and "港の歩道橋" in answer.text
    assert "照明" not in answer.text
    assert not select(page, "湖畔の横幅は\uff1f", 150).matched
    specific = select(page, "照明は何色\uff1f", 150)
    assert "照明" in specific.text and "37 m" not in specific.text


def test_specific_section_and_named_field_keep_their_place_as_the_box_starts_to_fit() -> None:
    page = (
        "# 青湖\n\n| 青湖 | 數值 |\n| --- | --- |\n| 岸線 | 42公里 |\n| 面積 | 17公頃 |\n\n"
        "**青湖**是北方的一座湖泊。\n\n## 夜間開放\n\n夜間開放時間是晚上九點鐘。\n\n"
        "## 生物\n\n青湖常有水鳥。\n\n" + "附錄。 " * 150
    )
    for budget in (60, 73, 74, 76, 80):
        assert "九點鐘" in select(page, "青湖的夜間開放時間是多少", budget).text
        assert "42公里" in select(page, "青湖的岸線是多少", budget).text
    differently_headed = page.replace("## 夜間開放", "## 管理標準")
    assert "九點鐘" in select(differently_headed, "青湖的夜間開放時間是多少", 80).text
    for first_limit, next_limit in ((73, 80), (80, 73)):
        history: History = {}
        first = selection(page, "青湖的岸線是多少", first_limit)
        remember(history, first.visible, "one")
        second = selection(page, "青湖的岸線是多少", next_limit, seen=history)
        assert "42公里" in first.excerpt.text and "42公里" not in second.excerpt.text
    for budget in (73, 74, 75, 76):
        assert "17公頃" in select(page, "青湖的高度是多少", budget).text


def test_subsections_and_numbered_records_are_not_an_article_fact_box() -> None:
    records = "\n".join(f"| 觀測站{i} | 第{i}號年度讀數 |" for i in range(100))
    page = (
        "## 古代\n\n| 項目 | 數量 |\n| --- | --- |\n| 戶籍 | 427戶 |\n| 軍隊 | 300人 |\n\n"
        "資料記載古代有城門。\n\n## 近代\n\n資料顯示古道已消失。\n\n## 現代\n\n資料仍在整理。"
    )
    assert "427戶" not in select(page, "資料的寬度是多少", 125).text
    page = (
        f"# 青湖\n\n**青湖**是淡水湖。\n\n| 測站 | 資料 |\n| --- | --- |\n{records}\n\n"
        "## 管理\n\n青湖管理處。\n\n" + "附錄。 " * 1000
    )
    assert "年度讀數" not in select(page, "青湖的高度是多少", 1000).text


def test_compact_opening_keeps_the_authored_history_across_budgets_and_subjects() -> None:
    link = "x" * 175
    page = (
        f"# 青湖\n\n**青湖**有[周長](/{link})四十二公里。\n\n"
        "## 史料\n\n青湖的得名。\n\n## 生物\n\n青湖常有水鳥。\n\n" + "參考。 " * 300
    )
    for small, large in ((120, 500), (500, 120)):
        history: History = {}
        first = selection(page, "青湖的高度是多少", small)
        assert "四十二公里" in first.excerpt.text
        remember(history, first.visible, "one")
        assert (
            "四十二公里"
            not in selection(page, "青湖的高度是多少", large, seen=history).excerpt.text
        )

    def readings(name: str) -> str:
        extra = "\n".join(f"| 水位{i} | 第{i}號讀數 |" for i in range(30))
        return (
            f"# {name}\n\n| {name} | 參數 |\n| --- | --- |\n"
            f"| [水面](/{name}{link}) | 42平方公里 |\n"
            f"{extra}\n\n**{name}**是淡水湖。\n\n## 簡史\n\n{name}有一座小橋。"
        )

    history = {}
    first = selection(readings("青湖"), "青湖的水面是多少", 130)
    assert "42平方公里" in first.excerpt.text
    remember(history, first.visible, "one")
    assert (
        "42平方公里"
        in selection(readings("藍湖"), "藍湖的水面是多少", 130, seen=history).excerpt.text
    )


def test_mixed_script_subject_keeps_its_printed_definition_and_glued_edit_link() -> None:
    page = (
        "# 銀灣[編輯](/edit)\n\n**银湾**(外語:Silver Inlet)是潟湖。水深十九米。\n\n"
        "## 旅游\n\n銀灣常有遊船。\n\n## 測繪\n\n深浅的测量方法各异。\n\n"
        "## 生物\n\n银湾有海鳥。\n\n" + "附錄。 " * 100
    )
    for heading in ("銀灣[編輯](/edit)", "銀灣编辑", "银湾"):
        for subject in ("银湾", "銀灣"):
            answer = select(
                page.replace("銀灣[編輯](/edit)", heading), f"{subject}的深浅是多少?", 95
            )
            assert "水深十九米" in answer.text and "**银湾**" in answer.text
    assert "十九米" not in select(page, "赤湾的深浅是多少?", 95).text
    traditional = "# 銀灣[编辑](/edit)\n\n**銀灣**是潟湖。\n\n## 魚種\n\n" + "附錄。 " * 120
    for query in ("银湾", "银湾多深?"):
        answer = select(traditional, query, 75)
        assert answer.matched and not answer.absent and "**銀灣**是潟湖" in answer.text
    assert not select(traditional, '"银湾"', 75).matched


def test_a_split_mixed_script_definition_keeps_its_first_sentence() -> None:
    link = "x" * 150
    page = (
        "# 銀灣\n\n**银湾**(英語:Silver Inlet)由[海港](/" + link + ")注水,水深十九米。"
        "\n\n## 測繪\n\n深浅的测量方法各异。\n\n" + "附錄。 " * 100
    )
    assert "水深十九米" in select(page, "银湾的深浅是多少?", 85).text


def test_unnamed_subject_keeps_the_exact_field_among_competing_measurements() -> None:
    page = (
        "# 潮見台\n\n| 観測所 | 現在値 |\n| --- | --- |\n"
        "| [水深](/gauge) | 37 m |\n| 流速 | 82 cm/s |\n\n**潮見台**は観測所。\n\n"
        "## 水深\n\nメートルで表した古い記録は十八。\n\n"
        "## 測器\n\nメートルで表す測量法。\n\n## 航路\n\n船が通う。\n\n" + "資料。 " * 150
    )
    result = select(page, "水深は何メートルですか", 110)
    assert "37 m" in result.text and "古い記録" in result.text
    assert "82 cm/s" not in result.text and "観測所。" not in result.text
    for other in ("測量法は何ですか", '測量法は何ですか "水深計"'):
        assert "37 m" not in select(page, other, 110).text
    # A longer field name and a URL containing the term do not name the requested field.
    different = page.replace("[水深](/gauge)", "[水深計](/水深)")
    assert "37 m" not in select(different, "水深は何メートルですか", 70).text
    gauge = page.replace(
        "## 水深\n\nメートルで表した古い記録は十八。", "## 水深計\n\n水深計の最大測定距離は90 m。"
    )
    answer = select(gauge, "水深計の最大測定距離は何メートルですか", 85)
    assert "90 m" in answer.text and "37 m" not in answer.text


def test_folding_a_shorter_place_name_does_not_answer_for_another_place() -> None:
    page = "# 銀灣[編輯](/edit)\n\n**銀灣**是潟湖。水面距海平面十九米。"
    for query in ("东银湾多深?", "银湾水库多深?", "银湾大桥有多高?"):
        assert not select(page, query, 95).matched
    assert "十九米" in select(page, "请问银湾多深?", 95).text


def test_quoting_the_printed_subject_preserves_its_opening() -> None:
    page = (
        "# 青湖\n\n| 青湖 | 數值 |\n| --- | --- |\n| 水面 | 十九米 |\n| 面積 | 二十里 |\n\n"
        "**青湖**是一座淡水湖。\n\n## 測量\n\n高度的測量方法仍然存在分歧。\n\n" + "資料。 " * 90
    )
    assert "十九米" in select(page, '"青湖"的高度是多少?', 150).text
