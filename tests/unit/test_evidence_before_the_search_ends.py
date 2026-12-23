"""`/v1/evidence` reads the pages of the order so far (docs/DESIGN.md section 10, Asked ahead)."""

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from hearth.answers.evidence.compose import begin_picking, render
from hearth.config import EvidenceEarlySettings
from hearth.daemon import evidence_answer
from hearth.models import SearchOptions, SearchResponse, SearchResult
from hearth.reply_memo import one_reply, remembering
from hearth.search.listing import Listing
from hearth.tools.requests import EvidenceAnswer, EvidenceRequest
from tests.support.fake_engine import page
from tests.unit.test_evidence_answer import ListBackend, TimedEngine, daemon, site

# Three engines each name another page first, so no two agree on any; the fourth is late.
LISTS = {
    "one": (0.0, ["a", "x"]),
    "two": (0.05, ["b", "y"]),
    "three": (0.1, ["c", "z"]),
    "late": (0.7, ["a", "b"]),
}


async def started(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    early: EvidenceEarlySettings,
    query: str = "question",
) -> tuple[EvidenceAnswer, dict[str, float]]:
    engine = TimedEngine()
    body = EvidenceRequest(
        cwd=str(tmp_path),
        query=query,
        options=SearchOptions(engines=",".join(LISTS)),
        pages=3,
        wait_s=3,
    )
    backend = ListBackend(LISTS, snippet="A reader's question and its answer.")
    async with daemon(monkeypatch, engine, early, backend) as connect, connect() as http:
        sent = asyncio.get_running_loop().time()
        response = await http.post("/v1/evidence", json=body.model_dump(mode="json"))
    assert response.status_code == 200, response.text
    return EvidenceAnswer.model_validate(response.json()), {
        url: at - sent for url, at in engine.started.items()
    }


@pytest.mark.slow
async def test_the_first_pages_are_read_once_three_engines_gave_their_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reply, times = await started(monkeypatch, tmp_path, EvidenceEarlySettings())
    # Read at the third answer (0.1 s), not at the fourth (0.7 s).
    assert {site("a"), site("b"), site("c")} <= times.keys()
    assert max(times[site(name)] for name in "abc") < 0.6
    assert reply.search_ms >= 650  # engines a caller names are all waited for
    read = [p.url for p in reply.pages if p.document is not None and p.document.ok]
    assert read[:3] == [r.url for r in reply.search.results][:3]


@pytest.mark.slow
async def test_every_order_of_a_call_reuses_the_work_of_the_ones_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kept: list[bool] = []
    fuse = Listing.fuse

    async def watched(self: Listing, *args: Any, **kwargs: Any) -> SearchResponse:
        kept.append(remembering())
        return await fuse(self, *args, **kwargs)

    monkeypatch.setattr(Listing, "fuse", watched)
    await started(monkeypatch, tmp_path, EvidenceEarlySettings())
    # Three orders so far and the search's own; none for the last engine's answer.
    assert kept == [True] * 4


@pytest.mark.slow
async def test_switched_off_the_pages_wait_for_the_final_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    early = EvidenceEarlySettings(settled=0, ahead=0, pick=False)
    reply, times = await started(monkeypatch, tmp_path, early)
    assert min(times.values()) >= 0.65
    assert reply.search_ms >= 650


@pytest.mark.slow
async def test_a_question_that_names_its_site_is_not_read_ahead(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    query = "question site:docs.example.com"
    _, times = await started(monkeypatch, tmp_path, EvidenceEarlySettings(), query)
    assert times and min(times.values()) >= 0.65


def test_picking_page_by_page_leaves_the_reply_as_it_is() -> None:
    question = "how long is the river bridge"
    texts = [
        "# River bridge\n\nThe bridge is 1,280 metres long.\n\n| Part | Length |\n|---|---|\n"
        "| Main span | 1,280 m |\n| Side span | 343 m |\n\nIt opened in 1937.",
        "# History\n\nWork on the bridge began in 1933.\n\nThe river is 90 metres deep there.",
    ]
    documents = [page(site(str(n)), text=text) for n, text in enumerate(texts)]
    response = SearchResponse(
        query=question,
        results=tuple(SearchResult(title=d.title or "", url=d.url) for d in documents),
    )
    plain = render(response, documents, question, 4_000)
    with one_reply():
        for document in documents:
            begin_picking(document, question, 4_000)
        assert render(response, documents, question, 4_000) == plain


class CoreBackend(ListBackend):
    """The default engines, for a call that names none."""

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/config":
            listed = [{"name": n, "enabled": True, "categories": ["general"]} for n in self.lists]
            return httpx.Response(200, json={"engines": listed})
        return await super().__call__(request)


@pytest.mark.slow
async def test_pages_are_picked_from_early_only_for_a_reply_built_here(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picked: list[str] = []
    monkeypatch.setattr(evidence_answer, "_pick", lambda document, _: picked.append(document.url))
    # The command line asks /v1/evidence and builds its reply in its own process.
    await started(monkeypatch, tmp_path, EvidenceEarlySettings(pick=True))
    assert picked == []
    core = dict(zip(("duckduckgo web", "yahoo", "yandex", "naver"), LISTS.values(), strict=True))
    backend = CoreBackend(core, snippet="A reader's question and its answer.")
    call = {"cwd": str(tmp_path), "source": "mcp", "arguments": {"question": "question"}}
    async with (
        daemon(monkeypatch, TimedEngine(), EvidenceEarlySettings(pick=True), backend) as connect,
        connect() as http,
    ):
        response = await http.post("/v1/reply/tools/evidence", json=call)
    assert response.status_code == 200 and picked, response.text
