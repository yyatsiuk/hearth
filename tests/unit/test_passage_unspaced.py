"""Questions in scripts written without spaces narrow a long page as an English one does."""

# Chinese and Japanese text is written with full-width punctuation.
# ruff: noqa: RUF001

from hearth.answers.passages.select import select

COMMON = "这里介绍办理手续的一般说明，请按照要求准备材料。"


def page(*sections: tuple[str, list[str]]) -> str:
    parts = ["# 港澳通行证续签指南"]
    for heading, paragraphs in sections:
        parts.append(f"## {heading}")
        parts.extend(paragraphs)
    return "\n\n".join(parts) + "\n"


def test_a_distinctive_word_outweighs_a_pair_on_every_paragraph() -> None:
    markdown = page(
        ("办理流程", [f"第{n}步：{COMMON}" for n in range(1, 13)]),
        ("其他方式", ["在自助机上办理续签，几分钟即可完成，无需排队。"]),
    )
    excerpt = select(markdown, "自助机 办理", 300)

    assert excerpt.matched
    assert "在自助机上办理续签" in excerpt.text
    # "办理" is in every paragraph; it alone does not earn a place.
    assert excerpt.text.count(COMMON) <= 2


def test_a_heading_naming_the_question_brings_its_section_text() -> None:
    markdown = page(
        ("办理条件", [f"条件{n}：{COMMON}" for n in range(1, 9)]),
        ("办理地点", ["出入境接待大厅或派出所出入境证件受理窗口。", "工作日上午九点至下午五点。"]),
        ("办理材料", [f"材料{n}：{COMMON}" for n in range(1, 9)]),
    )
    excerpt = select(markdown, "办理地点 地址", 400)

    assert "## 办理地点" in excerpt.text
    assert "出入境接待大厅或派出所出入境证件受理窗口。" in excerpt.text


def test_a_word_inside_a_run_of_letters_is_found() -> None:
    rows = "\n".join(f"| 部品{n} | {n},000円 |" for n in range(40))
    markdown = (
        "# エアコン修理の料金\n\n| 作業 | 料金 |\n| --- | --- |\n"
        "| 冷媒ガス補充（R32） | 20,000円〜 |\n" + rows + "\n"
    )
    for query in ("ガス補充 料金 円", "ガス補充、料金"):
        excerpt = select(markdown, query, 300)
        assert excerpt.matched, query
        assert "冷媒ガス補充（R32）" in excerpt.text, query
