"""Follow a focused read back to its original prose or PDF window."""

import json
import re

import pytest

from hearth.models import Document
from hearth.output.document import render_document
from hearth.reading.focus import PDF_SEARCH, current_focus
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.reply_service import installed_replies
from tests.unit.test_read_continuations import invoke, next_step

URL = "https://example.org/handbook"


@pytest.mark.parametrize(
    ("label", "body"),
    [
        ("Article VI", "\n\nThe meter reads fifty."),
        ("# Article VI", ""),
    ],
)
def test_read_on_opens_the_first_shown_passage(label: str, body: str) -> None:
    introduction = "See Article VI in the index.\n\n" + "No rain recorded. " * 24
    before = introduction + "\n\nArticle V\n\nA different rule.\n\n"
    passage = label + body
    doc = page(URL, text=before + passage + "\n\n# Article VII\n\nAnother rule.")

    reply = render_document(doc, 180, query="Article 6")
    assert passage in reply
    pointer = re.search(r"Read in context with offset=(\d+) and omit query", reply)
    assert pointer and int(pointer[1]) == len(before)
    reopened = render_document(doc, 180, offset=int(pointer[1]))
    assert f"---\n{passage}\n" in reopened


def test_read_on_is_available_alongside_other_matching_sections() -> None:
    text = "\n\n".join(
        f"## Station {i}\n\nThe amber stock lives in tray {i}.\n\n" + f"Wet bark in tray {i}. " * 12
        for i in range(6)
    )
    reply = render_document(page(URL, text=text), 170, query="amber stock")
    assert 'section="Station 2"' in reply
    assert f"offset={text.index('The amber stock')}" in reply


@pytest.mark.parametrize(
    ("facts", "first", "section", "passage", "limit"),
    [
        (
            "**Place** Gallery\n\n*Place facts from this page's own structured data (JSON-LD).*",
            "Glassworks",
            "Indigo dyeing workshops",
            "The demonstration starts at dawn.",
            260,
        ),
        *(
            (
                "**Product** Hand plane\n\n*Product facts from this page's own structured data.*",
                "Other options",
                "Assembly records",
                "| Source | State |\n| --- | --- |\n| Local | Open |",
                limit,
            )
            for limit in (300, 3000)
        ),
    ],
    ids=["place", "product-over-budget", "product-within-budget"],
)
def test_passage_after_facts_reopens_under_the_selected_heading(
    facts: str, first: str, section: str, passage: str, limit: int
) -> None:
    text = "\n\n".join(
        (facts, f"## {first}", passage, f"## {section}", passage, "## Notes", "Later notes. " * 40)
    )
    doc = page(URL, text=text)
    reply = render_document(doc, limit, query=section)
    assert f"## {section}\n\n{passage}" in reply
    assert f"offset={text.rindex(passage)}" in reply


@pytest.mark.parametrize("query", ["cerulean", "OCR cerulean"])
async def test_pdf_read_on_opens_the_window_containing_the_answer(
    monkeypatch: pytest.MonkeyPatch, query: str
) -> None:
    answer = "The cerulean solution changes color."
    pages = {
        1: "<!-- page 1 -->\n\n" + "Ordinary weather. " * 40,
        306: "<!-- page 306 (OCR) -->\n\n" + answer,
    }

    async def scrape(request: ScrapeRequest) -> Document:
        first = request.options.first_page
        searching = current_focus.get() is not None
        body = "\n\n".join(pages.values()) if searching else pages[first]
        return page(request.url, text=body).model_copy(
            update={
                "content_type": "pdf",
                "meta": {"pdf_first_page": str(first), PDF_SEARCH: str(searching).lower()},
            }
        )

    installed_replies(monkeypatch, scrape=scrape)
    args = {"url": URL, "query": query, "max_chars": 120}
    reply = await invoke("scrape " + json.dumps(args))
    assert answer in reply
    step = next_step(reply)
    next_args = json.loads(step.split(" ", 1)[1])
    assert next_args["first_page"] == 306
    assert "query" not in next_args and "section" not in next_args
    assert answer in await invoke(step)
