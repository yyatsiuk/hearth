"""T1 names a document and keeps the underlying fact. One search must show that name once."""

import io
import random
from collections.abc import Iterator
from pathlib import Path

from evals.capability.authors import prepare
from evals.capability.find_b3 import (
    DocumentName,
    SearchHit,
    dial_for,
    name_is_unique,
    pdf_identity,
    t1_question,
)
from evals.capability.fixture import FixtureModels
from evals.capability.network import Reject
from evals.capability.pools_index import Candidate
from evals.capability.sample import draw
from evals.capability.tasks import Record
from pypdf import PdfWriter

NAME = DocumentName("Tile notes", "Example Press", "1999")
LABEL = "Tile notes (Example Press, 1999)"


def test_the_prompt_names_the_document_and_not_its_url() -> None:
    url = "https://osti.example/a.pdf"
    prose = t1_question("Which marker identifies a completed tile?", url, LABEL)
    assert prose == f"In {LABEL}, which marker identifies a completed tile?"
    assert url not in prose and "http" not in prose
    fixed = t1_question(f"In {url}, what is column 'marker' for the row?", url, LABEL)
    assert fixed.startswith(f"In {LABEL},") and url not in fixed
    assert t1_question(f"See https://other.example/x and {url}", url, LABEL) == ""


def test_one_search_must_find_that_document_and_no_other() -> None:
    own = SearchHit("Tile notes", "https://osti.example/a.pdf")
    assert name_is_unique(NAME, [own], "https://osti.example/a.pdf")
    other = SearchHit("Tile notes", "https://mirror.example/a.pdf")
    assert not name_is_unique(NAME, [own, other], "https://osti.example/a.pdf")
    assert not name_is_unique(NAME, [], "https://osti.example/a.pdf")
    assert not name_is_unique(NAME, [SearchHit("Unrelated", "https://osti.example/a.pdf")], own.url)


def test_each_source_keeps_its_very_hard_dial() -> None:
    assert dial_for("pdf") == "B2"
    assert dial_for("csv") == "B3" and dial_for("xlsx") == "B3"
    assert dial_for("page") == "B4"
    assert dial_for("video") == "B7"
    try:
        dial_for("docs")
    except Reject:
        pass
    else:
        raise AssertionError("an unexpected kind was accepted")


def test_pdf_metadata_supplies_the_name(tmp_path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(72, 72)
    writer.add_metadata(
        {"/Title": "Tile notes", "/Author": "Example Press", "/CreationDate": "D:19990101120000Z"}
    )
    raw = io.BytesIO()
    writer.write(raw)
    path = tmp_path / "notes.pdf"
    path.write_bytes(raw.getvalue())
    assert pdf_identity(path) == {
        "title": "Tile notes",
        "publisher": "Example Press",
        "year": "1999",
    }


def test_the_authored_fact_is_unchanged(tmp_path: Path) -> None:
    url = "https://osti.example/a.pdf"
    evidence = {
        "blocks": ["The workshop uses cobalt as its marker for completed ceramic tiles."],
        "locator": "char 0",
        "title": "Tile notes",
        "valid_as_of": "2030-01-01",
        "document_label": LABEL,
    }
    task = prepare(
        "T1", 1, url, evidence, random.Random(1), invoke=FixtureModels(), runtime=tmp_path
    )
    assert task["gold"] == "cobalt"
    assert task["question"].startswith(f"In {LABEL},")
    assert url not in task["question"]


class Named:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits
        self.queries: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        yield Candidate(
            "https://osti.example/a.pdf",
            "pdf",
            title="Tile notes",
            publisher="Example Press",
            year="1999",
        )

    def check(self, url: str) -> None:
        pass

    def capture(
        self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
    ) -> tuple[str, Record]:
        assert tier == "very hard"
        return c.url, {
            "blocks": ["cobalt"],
            "title": c.title,
            "publisher": c.publisher,
            "year": c.year,
            "answer": "cobalt",
            "question": "Which marker?",
        }

    def search(self, query: str) -> list[SearchHit]:
        self.queries.append(query)
        return self.hits

    def kept(self, task: Record) -> None:
        pass


def write(row: str, n: int, url: str, evidence: Record, rng: random.Random) -> Record:
    return {
        "id": f"{row}-{n:02d}",
        "row": row,
        "url": url,
        "gold": evidence["answer"],
        "question": evidence["document_label"],
    }


def test_a_shared_name_is_rejected_and_a_unique_name_is_kept() -> None:
    own = SearchHit("Tile notes", "https://osti.example/a.pdf")
    shared = Named([own, SearchHit("Tile notes", "https://mirror.example/notes")])
    log: list[Record] = []
    # The only candidate's name is shared, so the row cannot be filled.
    try:
        draw("seed", {"T1": ("osti",)}, shared, write, log.append)
    except Exception as error:
        assert type(error).__name__ == "PoolError"
    else:
        raise AssertionError("a shared name was kept")
    assert log[-1]["reason"] == "document name is not unique"
    assert len(shared.queries) == 1
    unique = Named([own])
    tasks = draw("seed", {"T1": ("osti",)}, unique, write, lambda _: None)
    assert tasks[0]["gold"] == "cobalt"
    assert tasks[0]["question"] == LABEL
    assert len(unique.queries) == 1
