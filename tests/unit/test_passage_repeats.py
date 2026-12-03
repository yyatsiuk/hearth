"""A passage reply holds its size limit and shows a page's repeated article once."""

# Chinese text is written with full-width punctuation.
# ruff: noqa: RUF001

import pytest

from hearth.answers.passages.blocks import blocks
from hearth.answers.passages.repeats import repeated
from hearth.answers.passages.select import select

SELF_SERVICE = "**三、自助受理机办理**"
STEPS = "在自助机上按操作提示办理，将证件和回执单交至自助办理接待窗口，缴纳费用后领取证件。"
OTHER = "这里是与问题无关的一段说明文字，介绍其他事项和一般注意事项，请仔细阅读本页内容。"


def article() -> list[str]:
    return [
        "## 办理条件",
        *(f"条件{n}：{OTHER}" for n in range(1, 7)),
        "## 办理流程",
        "**一、网上预申请**",
        f"网上预约后到大厅办理。{OTHER}",
        SELF_SERVICE,
        STEPS,
        "**注：**现役军人等人员暂不能办理此类业务。",
        "## 办理地点",
        "**出入境接待大厅**或**派出所出入境证件受理窗口**",
    ]


def links(count: int) -> str:
    return "相关推荐 " + "".join(
        f"[北京自助机办理地点一览{n}](https://bj.example.com/zffw/2023/33{n:04d}.shtm)"
        for n in range(count)
    )


def twice() -> str:
    # The markup holds the article a second time below the page's own lists.
    filler = [f"### 推荐{n}\n\n{OTHER}" for n in range(12)]
    return "\n\n".join(["# 续签指南", *article(), links(14), *filler, *article()]) + "\n"


def test_a_second_copy_of_the_article_is_shown_once() -> None:
    for limit in (2_500, 6_000):  # a page within the limit comes back whole
        excerpt = select(twice(), "办理地点 地址 自助机", limit)

        assert excerpt.text.count("三、自助受理机办理") == 1
        assert excerpt.text.count(STEPS) == 1
        assert "派出所出入境证件受理窗口" in excerpt.text
        # The copy's words are skipped, not shown.
        assert excerpt.shown_words * 2 < excerpt.total_words


@pytest.mark.parametrize("limit", [600, 1_000, 1_500, 2_500])
def test_long_link_lines_never_take_a_reply_past_its_limit(limit: int) -> None:
    excerpt = select(twice(), "办理地点 地址 自助机", limit)

    assert len(excerpt.text) <= limit


def test_a_repeated_label_or_card_is_each_items_own() -> None:
    cards = "\n\n".join(
        f"- **Apartment {n}**\n\n  **Available Date:** Now\n\n  All-In Price\n\n"
        "  - Quartz countertops\n\n  - Stainless steel appliances\n\n  - Wood plank flooring"
        for n in range(3)
    )
    page = blocks(f"# Units\n\n{cards}\n", 2_500)

    assert repeated(page) == frozenset()


def test_one_repeated_paragraph_is_not_a_copy_of_the_article() -> None:
    line = "Delivery as soon as tomorrow. Shipping arrives Saturday, pickup as soon as 2pm today."
    markdown = f"# Item\n\n## Buy\n\n{line}\n\n## More items to consider\n\n{line}\n"

    assert repeated(blocks(markdown, 2_500)) == frozenset()
