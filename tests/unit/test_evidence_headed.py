"""In evidence, a section headed by the question's word outranks a line that only repeats it."""

# Chinese text is written with full-width punctuation.
# ruff: noqa: RUF001

import pytest

from hearth.answers.evidence import ranking as evidence_ranking
from hearth.answers.evidence.compose import render
from hearth.answers.evidence.sources import sources
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page

QUESTION = "北京 港澳通行证 续签 办理流程"
GUIDE = "https://bj.example.com/zffw/renew.shtm"
OTHER = "https://other.example.com/guide.html"
WAYS = ("1.网上预申请后到大厅办理;", "2.直接去大厅办理;", "3.自助受理机办理;")
TRAIL = "北京本地宝 > 办事指南 > 北京出入境 > 北京港澳通行证 > 北京港澳通行证续签指南"
NOTE = "北京港澳通行证续签需要本人到场办理，北京港澳通行证续签的材料以窗口要求为准。"


def guide() -> str:
    filler = [f"## 其他事项{n}\n\n第{n}条：{NOTE}\n\n补充：{NOTE}" for n in range(30)]
    return "\n\n".join(
        [
            "# 北京港澳通行证续签指南",
            TRAIL,
            "办理流程",
            "打开APP",
            "## 办理条件",
            *(f"条件{n}：{NOTE}" for n in range(4)),
            "## 办理流程",
            "**续签申请有三种办理方式：**",
            *WAYS,
            *filler,
        ]
    )


def other() -> str:
    lines = [f"北京港澳通行证续签说明第{n}条：{NOTE}" for n in range(40)]
    return "\n\n".join(["# 港澳通行证续签", *lines])


def reply(question: str, budget: int, *pages: tuple[str, str]) -> str:
    results = tuple(SearchResult(title=url, url=url, snippet="") for url, _ in pages)
    docs = tuple(page(url, text=text) for url, text in pages)
    return render(SearchResponse(query=question, results=results), docs, question, budget)


@pytest.mark.parametrize("budget", [1_000, 1_500, 4_000])
def test_the_section_under_the_questions_heading_is_quoted(budget: int) -> None:
    # The trail and the lone label hold every word of the question; the ways to apply
    # hold only "办理", which is on every line of the page.
    text = reply(QUESTION, budget, (OTHER, other()), (GUIDE, guide()))
    quoted = text[text.index(GUIDE) :]

    assert WAYS[0] in quoted and WAYS[1] in quoted


def _offers(question: str, *pages: tuple[str, str]) -> list[evidence_ranking.Offer]:
    results = tuple(SearchResult(title=url, url=url, snippet="") for url, _ in pages)
    docs = tuple(page(url, text=text) for url, text in pages)
    response = SearchResponse(query=question, results=results)
    items = sources(response, docs, 420, max_chars=4000, question=question)
    return evidence_ranking.offers(items, question, 420)[0]


@pytest.mark.parametrize(
    ("question", "markdown"),
    [
        pytest.param(
            "passport renewal process",
            "# Passport renewal\n\nHome > Passports > Passport renewal\n\nRenewal process\n\n"
            "## Renewal process\n\nMail the form with your old passport and a photo.\n\n"
            + "\n\n".join(f"## Note {n}\n\nPassport offices close on holidays." for n in range(9)),
            id="english-question",
        ),
        pytest.param(
            QUESTION,
            guide().replace(TRAIL, "本页为续签说明。").replace("办理流程\n\n打开APP", "说明"),
            id="no-label-line",
        ),
    ],
)
def test_without_a_label_or_an_unspaced_heading_word_nothing_changes(
    question: str, markdown: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _offers(question, (GUIDE, markdown))
    monkeypatch.setattr(evidence_ranking, "headed_first", lambda page, picks, *_: picks)

    assert _offers(question, (GUIDE, markdown)) == before
