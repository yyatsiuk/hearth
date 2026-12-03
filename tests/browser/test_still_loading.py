"""A page that never stops loading, read in real Chrome (docs/DESIGN.md 5, Still loading)."""

import time

import pytest

from hearth.engine import Engine
from hearth.engine.ladder.still_loading import WARNING
from hearth.models import ScrapeOptions
from hearth.output.render import render_document

pytestmark = pytest.mark.browser


async def _read(fixture_server: str, path: str) -> tuple[float, object]:
    async with Engine() as engine:
        await engine.scrape(fixture_server + "/article")  # Chrome's start is not the read
        started = time.monotonic()
        document = await engine.scrape(fixture_server + path, ScrapeOptions(timeout_s=5))
        return time.monotonic() - started, document


async def test_a_page_whose_text_arrived_is_read_as_it_stands(fixture_server: str) -> None:
    took, doc = await _read(fixture_server, "/never-ends")
    assert doc.status == "ok", doc  # type: ignore[attr-defined]
    assert "The evening ferry leaves the north pier" in doc.markdown  # type: ignore[attr-defined]
    assert WARNING in doc.diagnostics.warnings  # type: ignore[attr-defined]
    assert "was still loading when its time ran out" in render_document(doc)  # type: ignore[arg-type]
    assert took < 5.0, took


@pytest.mark.parametrize(
    ("path", "words"),
    [
        ("/never-ends-blank", "the page never finished loading and showed no text"),
        ("/no-response", "the site sent no response"),
    ],
)
async def test_without_text_the_error_says_what_was_seen(
    fixture_server: str, path: str, words: str
) -> None:
    took, doc = await _read(fixture_server, path)
    assert doc.status == "error" and doc.block and doc.block.kind == "timeout"  # type: ignore[attr-defined]
    assert words in doc.block.evidence, doc.block  # type: ignore[attr-defined]
    assert took < 5.5, took
