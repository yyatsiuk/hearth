"""One evidence search, with answer delivery kept separate from its subject."""

import asyncio

import httpx
import pytest

from hearth.answers.evidence.early_reads import EarlyReadSet
from hearth.answers.evidence.wording import wording
from hearth.config import EvidenceEarlySettings, SearchSettings, Settings
from hearth.daemon.evidence_answer import _answer, _records
from hearth.models import SearchOptions, SearchResult
from hearth.search.client import SearxngClient
from hearth.tools.requests import EvidenceRequest
from tests.support.platform import ABSOLUTE_CWD
from tests.unit.test_evidence_answer import TimedEngine


@pytest.mark.parametrize(
    ("question", "subject"),
    [
        ("気温とは何か。Give the official Japanese wording and its source.", "気温とは何か。"),
        ("Combien de jours ? (Citez le musée.)", "Combien de jours ?"),
        ("¿Cuándo fue? Responde en una frase.", "¿Cuándo fue?"),
        (
            "Find the opening year (edition 2). Cite the archive.",
            "Find the opening year (edition 2).",
        ),
        ('What does "cite the archive" mean?', 'What does "cite the archive" mean?'),
        ("Who published the official source code?", "Who published the official source code?"),
        ("What is this? Give its date and source.", "What is this? Give its date and source."),
        ("What are the masses of Alba and Vela?", "What are the masses of Alba and Vela?"),
        (
            "When was it built? Cite its source and list the architects.",
            "When was it built? list the architects.",
        ),
        (
            "How does it run? Answer in one sentence, then list its flags.",
            "How does it run? list its flags.",
        ),
        ("When? Cite its source site:agency.example", "When? Cite its source site:agency.example"),
    ],
)
def test_only_delivery_instructions_are_removed(question: str, subject: str) -> None:
    assert wording(question).query == subject


@pytest.mark.parametrize(
    "subject",
    [
        "¿Dónde se publica el calendario?",
        "What are the minimum wages?",
        "What are the ages of Alba, Vela and Mira, respectively?",
    ],
)
async def test_one_search_prefers_the_named_publisher_and_keeps_the_full_question(
    subject: str,
) -> None:
    question = subject + " Cita una fuente oficial de la UE."
    urls = ("https://calendar.gov/about", "https://agency.europa.eu/calendar")
    assert not wording(question).prefers(
        SearchResult(url="https://calendar.eu/page", title="Guide")
    )
    queries = []

    def backend(request: httpx.Request) -> httpx.Response:
        queries.append(request.url.params["q"])
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Calendario",
                        "url": u,
                        "content": subject,
                        "engines": ["one"],
                        "positions": [i],
                    }
                    for i, u in enumerate(urls, 1)
                ],
                "unresponsive_engines": [],
            },
        )

    search = SearxngClient(SearchSettings(min_interval_s=0), transport=httpx.MockTransport(backend))
    engine = TimedEngine()
    settings = Settings(evidence_early=EvidenceEarlySettings(enabled=False))
    reads = EarlyReadSet(
        engine, pages=1, most=1, until=asyncio.get_running_loop().time() + 3, prefer_s=0
    )
    body = EvidenceRequest(
        query=question, cwd=ABSOLUTE_CWD, pages=1, options=SearchOptions(engines="one")
    )
    try:
        answer = await _answer(search, reads, body, settings)
    finally:
        await search.close()
    assert queries == [subject]
    assert answer.search.query == question
    assert [r.url for r in answer.search.results] == list(reversed(urls))
    assert list(engine.started) == [urls[1]]


def test_latest_release_record_is_scoped_to_its_own_request() -> None:
    def titles(question: str) -> list[str]:
        return [
            r.title for r in _records(EvidenceRequest(query=question, cwd=ABSOLUTE_CWD), question)
        ]

    assert titles("Which Node.js version was this feature introduced in?") == []
    assert titles("When was Ruby 3.4 released?") == []
    assert titles("When was Node 16 LTS released?") == []
    assert titles("What is the latest Python version and the release date of Rust 1.50?") == [
        "Python's own release data"
    ]
    assert titles("What is the current Python version and how was tomllib added?") == [
        "Python's own release data"
    ]
    assert titles("What is the latest stable Go release?") == ["Go's own release data"]
    assert titles(
        "In which Node.js version was it added, and what is the current Rust release?"
    ) == ["Rust's own release data"]


def test_format_or_unnamed_citation_does_not_prefer_a_publisher() -> None:
    for directive in ("Answer in one sentence.", "Give the official source."):
        clean = wording("What is its mass? " + directive)
        assert clean.query == "What is its mass?" and not clean.preference
