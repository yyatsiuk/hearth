import logging
from pathlib import Path

import pytest

from conftest import PAGES
from hearth.engine import Engine

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("delay_ms", [800, 1200])
async def test_headings_and_skeleton_children_wait_for_delayed_notes(
    fixture_server: str, monkeypatch: pytest.MonkeyPatch, delay_ms: int
) -> None:
    fixture = Path(__file__).parent / "fixtures" / "skeleton-chapters.html"
    monkeypatch.setitem(PAGES, "/skeleton-chapters", fixture.read_text(encoding="utf-8"))
    async with Engine() as engine:
        doc = await engine.scrape(f"{fixture_server}/skeleton-chapters?delay={delay_ms}")
    chapters = [i for i in range(1, 7) if f"WORKSHOPCHAPTER{i}" in doc.markdown]
    evidence = (delay_ms, chapters, doc.stats.words, doc.diagnostics.scroll_ms)
    logging.getLogger(__name__).info(
        "Skeleton fixture: delay=%d ms, chapters=%d/6, words=%d, scroll=%s ms",
        delay_ms,
        len(chapters),
        doc.stats.words,
        doc.diagnostics.scroll_ms,
    )
    assert doc.ok, doc.error
    assert chapters == list(range(1, 7)), evidence
    assert all(f"chapter{i}note59" in doc.markdown for i in range(1, 7)), evidence
    assert doc.stats.words >= 400, evidence
    assert doc.diagnostics.scroll_ms is not None and doc.diagnostics.scroll_ms < 4200, evidence
