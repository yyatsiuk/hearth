"""Answers and continuations on long pages at the ordinary scrape defaults."""

import json

import pytest

from hearth.answers.passages.select import select
from hearth.models import Document
from hearth.output.document import render_document
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.passages_only import passages_only
from tests.support.reply_service import installed_replies
from tests.unit.test_read_continuations import invoke, next_step

URL = "https://example.org/notes"


def test_version_heading_owns_its_feature_among_repeated_release_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    body = "\n\n".join(
        f"## 2.{n}.0 (2025-05-01)\n\n### Features\n\n"
        f"This release adds blue filter support for {'cobalt' if n == 27 else 'copper'}."
        for n in range(80)
    )
    reply = render_document(page(URL, text=body), query="2.27.0 blue filter support release")
    assert "cobalt" in reply and "## 2.27.0" in reply
    assert len(reply) < 5500
    assert "section=" in reply or "offset=" in reply


@pytest.mark.parametrize("spelling", ["k<sub>width</sub>", "k width"])
def test_numeric_assignments_keep_the_printed_subscript(spelling: str) -> None:
    text = "\n\n".join(
        f"## Mode {n}\n\nThe base model uses a group of parallel workers on channel {n}."
        for n in range(30)
    )
    text += f"\n\n## Dimensions\n\nThe pipeline sets {spelling} = 384.\n\nIt uses h = 6 workers."
    result = select(text, "number of workers h and k_width base model", 430)
    assert not result.absent
    assert f"{spelling} = 384" in result.text and "h = 6" in result.text


def test_caption_between_a_missing_value_and_its_source_note() -> None:
    text = (
        "# Sensor report\n\n```\nWe did not collect the data. Annual comparisons are unavailable."
        "\n```\n\nTable: Sensor changes\n\n| Sensor | Monthly | Annual |\n| --- | --- | --- |\n"
        "| West unit | 4 | \\- |\n| East unit | 3 | 7 |\n\n" + "Supplemental text. " * 75
    )
    result = select(text, "West unit annual", 480)
    assert "| West unit |" in result.text and "Annual comparisons are unavailable." in result.text


def test_page_title_is_answered_from_the_document() -> None:
    doc = page(URL, text="Unrelated page body. " * 150).model_copy(update={"title": "Field guide"})
    reply = render_document(doc, query="What is the page title?")
    assert 'Title: "Field guide"' in reply and "Nothing matched" not in reply
    assert "Unrelated page body" not in reply


@pytest.mark.parametrize("outline", [True, False])
async def test_unmatched_read_continues_the_original_text_without_query(
    monkeypatch: pytest.MonkeyPatch, outline: bool
) -> None:
    passages_only(monkeypatch)
    body = ("# North\n\n" if outline else "") + "Each sample has a number. " * 98
    body += ("\n\n# South\n\n" if outline else "\n\n") + "End of the field guide."

    async def scrape(request: ScrapeRequest) -> Document:
        assert request.browser == "public" and request.options.fallback is False
        return page(request.url, text=body)

    installed_replies(monkeypatch, scrape=scrape)
    reply = await invoke(
        "scrape "
        + json.dumps({"url": URL, "query": "ambergris", "browser": "public", "fallback": False})
    )
    assert "Nothing matched" in reply and len(reply) < 2300
    step = next_step(reply)
    args = json.loads(step.split(" ", 1)[1])
    end = args["offset"]
    assert "query" not in args and (end == 0 if outline else 0 < end <= 1500)
    if not outline:
        assert body[:end] in reply
    continued = await invoke(step)
    assert body[end:].strip() in continued


def test_version_cross_reference_can_be_answered_in_a_later_release() -> None:
    padding = "Routine maintenance notes. " * 95
    text = (
        f"## 4.1.0\n\n{padding}\n\n## 4.2.0\n\nInstallation instructions.\n\n{padding}\n\n"
        "## 4.3.0\n\nFixed the packet reassembly regression introduced in 4.2.0."
    )
    result = select(
        text, "Which release fixed the packet reassembly regression introduced in 4.2.0?", 500
    )
    assert "## 4.3.0" in result.text and "Fixed the packet reassembly" in result.text


def test_subscript_prose_and_competing_parameter_definitions() -> None:
    filler = "The design includes several processing stages. " * 14
    text = (
        f"# Pilot\n\nThe pilot encoder sets d<sub>size</sub> = 64.\n\n{filler}\n\n"
        f"# Production\n\nThe production speech encoder has d<sub>size</sub> = 512.\n\n{filler}"
    )
    assert "512" in select(text, "d_size for the production speech encoder", 115).text
    prose = text.replace(" = 512", " is set to 512").replace(" = 64", " is set to 64")
    excerpt = select(prose, "d_size", 320)
    assert excerpt.matched and not excerpt.absent and "d<sub>size</sub>" in excerpt.text


def test_an_exact_setting_inside_an_oversized_code_block(monkeypatch: pytest.MonkeyPatch) -> None:
    passages_only(monkeypatch)
    body = "\n".join(f"option_{n} = {n}" for n in range(400))
    text = f"# Options\n\n```toml\n{body}\nnetwork_retries = 83\n```"
    reply = render_document(page(URL, text=text), query="network_retries")
    assert "network_retries = 83" in reply and len(reply) < 5000
    tight = render_document(page(URL, text=text), 200, query="network_retries")
    assert f"offset={text.index('network_retries')}" in tight


def test_numeric_question_prefers_a_value_next_to_its_unit() -> None:
    text = "\n\n".join(
        f"Entry {n} discusses how many octets can fit in a record slot." for n in range(50)
    )
    text += "\n\n## Record format\n\nA record is 72 octets long."
    assert "72 octets" in select(text, "How many octets are in a record?", 300).text


def test_weak_vocabulary_overlap_keeps_section_leads_under_a_bounded_budget() -> None:
    text = "\n\n".join(
        f"## Notebook {n}\n\nA field survey records the sample in tray {n}.\n\n"
        + ("Copper residues develop a blue patina." if n == 12 else "Ordinary readings follow.")
        + "\n\n"
        + (f"Survey log {n} describes a different specimen. " * 16)
        for n in range(26)
    )
    reply = render_document(
        page(URL, text=text), query="survey copper tarnishing discoloration chemistry formation"
    )
    assert "Copper residues develop a blue patina." in reply
    assert len(reply) < 9300


def test_rare_code_answer_survives_expanded_prose_context() -> None:
    sections = []
    for n in range(65):
        lead = f"## Chapter {n}\n\nA field survey records the sample in tray {n}.\n\n"
        log = (f"Survey log {n} describes a different specimen. " * 4).strip()
        if n == 20:
            log += "\n\n```toml\n" + "sensor = 12\n" * 6 + "fluxometer = 83\n```"
        sections.append(lead + log)
    reply = render_document(
        page(URL, text="\n\n".join(sections)),
        query="survey fluxometer sonic amplitude chemistry calibration spectral parameter",
    )
    assert "fluxometer = 83" in reply and len(reply) < 9300


@pytest.mark.parametrize("name", ["networkRetries", "request-timeout", "retries"])
def test_a_setting_with_a_multiline_value_in_a_long_example(name: str) -> None:
    text = "```python\n" + "opt = True\n" * 600 + f"{name} = (\n    83\n)\n```"
    excerpt = select(text, name, 160)
    assert f"{name} = (\n    83\n)" in excerpt.text
