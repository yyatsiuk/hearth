"""An evidence reply names the unlock step for an unread page behind a check a person can pass."""

from datetime import UTC, datetime

import pytest

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.named import named_reply
from hearth.engine.detect.checks import with_unlock_hint
from hearth.engine.detect.verdict import GENERIC_ADVICE
from hearth.models import BlockInfo, Document, SearchResponse, SearchResult
from hearth.tools.caller import Surface, replying
from hearth.tools.sets import ToolSet
from tests.support.fake_engine import page

QUESTION = "remote python developer vacancies salary"
READ = "https://jobs.example.org/python"
CHECKED = "https://board.example.com/vacancies?q=python&city=remote"
SECOND = "https://listings.example.net/python"
TEXT = "# Python developer\n\nRemote python developer vacancies pay a salary of 4,000 a month."
TOOL_STEP = f'call unlock(url="{CHECKED}"). It opens a Chrome window'


def blocked(url: str, kind: str = "cloudflare_challenge") -> Document:
    doc = Document(
        url=url,
        final_url=url,
        status="blocked",
        block=BlockInfo(kind=kind, evidence="check page", suggestion=sorted(GENERIC_ADVICE)[0]),
        fetched_at=datetime.now(UTC),
    )
    # The reader adds the unlock step to a passable block (engine/ladder/outcomes.py).
    return with_unlock_hint(doc, url)


def search_reply(*docs: Document, source: Surface = "mcp", tool_set: ToolSet = "core") -> str:
    results = tuple(SearchResult(title=doc.url, url=doc.url) for doc in docs)
    response = SearchResponse(query=QUESTION, results=results)
    with replying(source, "evidence", tool_set):
        return render(response, docs, QUESTION, 4000)


def test_a_search_reply_names_the_unlock_tool_for_a_checked_result() -> None:
    text = search_reply(page(READ, text=TEXT), blocked(CHECKED))
    advice = text.splitlines()[0]
    assert advice.startswith(f"[2] has a check a person can pass: {TOOL_STEP}"), advice
    assert "Missing a fact?" in advice and "4,000" in text
    assert "hearth unlock" not in text


@pytest.mark.parametrize(
    ("source", "tool_set", "step"),
    [
        ("mcp", "small", "ask the user to run `hearth unlock "),
        ("cli", "all", ": run `hearth unlock "),
    ],
)
def test_without_the_tool_the_command_is_named(
    source: Surface, tool_set: ToolSet, step: str
) -> None:
    text = search_reply(page(READ, text=TEXT), blocked(CHECKED), source=source, tool_set=tool_set)
    assert step in text.splitlines()[0] and "unlock(url=" not in text


def test_a_block_a_person_cannot_pass_gets_no_unlock_step() -> None:
    text = search_reply(page(READ, text=TEXT), blocked(CHECKED, kind="login_wall"))
    assert "unlock" not in text and "has a check" not in text


def test_one_page_is_named_and_the_others_are_counted() -> None:
    text = search_reply(page(READ, text=TEXT), blocked(CHECKED), blocked(SECOND))
    advice = text.splitlines()[0]
    assert TOOL_STEP in advice and "Also behind checks: [3]." in advice
    assert SECOND not in advice


def test_a_named_page_behind_a_check_gets_the_unlock_step_not_a_retry() -> None:
    docs = (page(READ, text=TEXT), blocked(CHECKED))
    response = SearchResponse(
        query=QUESTION, results=tuple(SearchResult(title=d.url, url=d.url) for d in docs)
    )
    with replying("mcp", "evidence", "core"):
        reply = named_reply(response, docs, 4000, source="mcp")
    assert TOOL_STEP in reply.text and "4,000" in reply.text
    assert f'"url": "{CHECKED}"' not in reply.text  # no scrape retry for the checked page


def test_named_pages_all_behind_checks_say_so_without_retries() -> None:
    docs = (blocked(CHECKED),)
    response = SearchResponse(query=QUESTION, results=(SearchResult(title=CHECKED, url=CHECKED),))
    with replying("mcp", "evidence", "core"):
        reply = named_reply(response, docs, 4000, source="mcp")
    assert reply.failed and reply.text.startswith("No passages from the named pages.")
    assert TOOL_STEP in reply.text and "scrape {" not in reply.text
