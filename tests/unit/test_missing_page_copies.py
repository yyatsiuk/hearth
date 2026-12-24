"""A page its own site says is gone does not hold up the pages read beside it."""

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.models import Document
from hearth.output.batch import render_batch
from tests.support.platform import ABSOLUTE_CWD
from tests.unit.engine.test_after_check_router import blocked
from tests.unit.engine.test_recovery_router import BODY, GONE, PAGE, RECENT, _doc, _snapshot
from tests.unit.test_connected_route_order import OTHER, SIBLING, readers, single
from tests.unit.test_evidence_connected import QUESTION, TEXT, ask

# Longer than any test waits: a reply that waits for such a copy never comes.
NEVER = 600.0
STEP = "`scrape` of this address alone looks for an archived copy."


def gone(url: str) -> Document:
    return _doc(url, "not_found", GONE).model_copy(update={"http_status": 404})


async def batch(http: httpx.AsyncClient, *urls: str, **extra: Any) -> list[Document]:
    async with asyncio.timeout(10):
        response = await http.post(
            "/v1/batch", json={"cwd": ABSOLUTE_CWD, "urls": list(urls), **extra}
        )
    response.raise_for_status()
    return [Document.model_validate(row) for row in response.json()]


def copied(doc: Document) -> bool:
    return doc.ok and "archived_copy" in doc.diagnostics.warnings


async def test_a_batch_leaves_when_only_a_copy_search_is_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, _services, _):
        public.pages |= {PAGE: gone(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[_snapshot()] = NEVER
        # The second call meets the remembered 404 and leaves in the same way.
        for _ in range(2):
            missing, live = await batch(http, PAGE, OTHER)
            assert missing.status == "not_found" and live.markdown == TEXT
            assert "copy_not_awaited" in missing.diagnostics.warnings
            assert STEP in render_batch((missing, live), 8_000, None)
        assert public.calls.count(PAGE) == 1

        # Read alone, the address still gets its copy, from the remembered 404.
        public.delay.clear()
        alone = await single(http)
        assert copied(alone) and "copy_not_awaited" not in alone.diagnostics.warnings
        assert public.calls.count(PAGE) == 1


async def test_a_remembered_404_without_a_copy_does_not_keep_the_batch_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, services, _):
        public.pages |= {PAGE: gone(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[_snapshot()] = NEVER
        await batch(http, PAGE, OTHER)
        services.captures.clear()
        alone = await single(http)
    assert alone.status == "not_found" and "copy_not_awaited" not in alone.diagnostics.warnings


async def test_a_copy_found_while_another_page_is_read_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, _services, _):
        public.pages |= {PAGE: gone(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[OTHER] = 1.0
        missing, live = await batch(http, PAGE, OTHER)
    assert copied(missing) and live.ok


async def test_a_batch_with_no_live_page_waits_for_every_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, services, _):
        services.captures[SIBLING] = RECENT
        later = _snapshot(original=SIBLING)
        public.pages |= {url: gone(url) for url in (PAGE, SIBLING)}
        public.pages[later] = _doc(later, markdown=BODY)
        public.delay[later] = 0.5  # the first copy in hand does not end the second's search
        rows = await batch(http, PAGE, SIBLING)
    assert all(map(copied, rows))


async def test_a_saved_batch_waits_for_the_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, _services, _):
        public.pages |= {PAGE: gone(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[_snapshot()] = 0.5
        missing, live = await batch(
            http, PAGE, OTHER, cwd=str(tmp_path), out_dir=str(tmp_path / "out")
        )
    assert copied(missing) and missing.saved_path and live.saved_path


async def test_a_blocked_page_keeps_its_copy_in_a_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, _services, _):
        refused = blocked().model_copy(update={"url": PAGE, "final_url": PAGE})
        public.pages |= {PAGE: refused, OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[_snapshot()] = 0.5
        row, live = await batch(http, PAGE, OTHER)
    assert copied(row) and live.ok


async def test_evidence_does_not_look_for_a_copy_of_a_missing_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, services, _):
        public.pages |= {PAGE: gone(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[_snapshot()] = NEVER
        async with asyncio.timeout(10):
            text = await ask(http, question=QUESTION, urls=[PAGE, OTHER])
        assert services.requests == []
        assert TEXT in text
        assert "not_found (http_404; `scrape` tries the archive)" in text
        public.delay.clear()
        assert copied(await single(http))


def refused(url: str) -> Document:
    return blocked().model_copy(update={"url": url, "final_url": url})


async def test_evidence_does_not_wait_for_the_copy_of_a_refused_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, _services, _):
        public.pages |= {PAGE: refused(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[_snapshot()] = NEVER
        async with asyncio.timeout(3):
            text = await ask(http, question=QUESTION, urls=[PAGE, OTHER])
        assert TEXT in text and "blocked (" in text
        assert "tries the archive" not in text and "web.archive.org" not in text
        # Read alone, the address still gets its copy.
        public.delay.clear()
        assert copied(await single(http))


async def test_evidence_keeps_a_refused_page_copy_found_while_another_page_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with readers(monkeypatch, archived=True) as (http, public, _services, _):
        public.pages |= {PAGE: refused(PAGE), OTHER: _doc(OTHER, markdown=TEXT)}
        public.delay[OTHER] = 1.0
        text = await ask(http, question=QUESTION, urls=[PAGE, OTHER])
    assert TEXT in text and "web.archive.org" in text
