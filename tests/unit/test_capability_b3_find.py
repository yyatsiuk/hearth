"""T1 names a document and keeps the underlying fact. One search must show that name once."""

import io
import random
from collections.abc import Iterator
from datetime import date
from pathlib import Path

from evals.capability.authors import prepare
from evals.capability.find_b3 import (
    DocumentName,
    dial_for,
    document_name,
    index_name,
    name_is_unique,
    pdf_identity,
    t1_question,
)
from evals.capability.fixture import FixtureModels
from evals.capability.grade_model import decide
from evals.capability.network import Reject
from evals.capability.pools_index import Candidate
from evals.capability.sample import _attempt_cap, draw
from evals.capability.tasks import Record, Task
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


def test_uniqueness_is_the_frame_and_does_not_ask_a_search_engine() -> None:
    assert name_is_unique(NAME, [])
    same = DocumentName("Tile notes", "Example Press", "1999")
    assert not name_is_unique(NAME, [same])
    other = DocumentName("Other notes", "Example Press", "1999")
    assert name_is_unique(NAME, [other])


def test_each_source_keeps_its_very_hard_dial() -> None:
    assert dial_for("pdf") == "B2"
    # The NIST frame yields record pages that the draw resolves to their PDF (pilot 2026-12-10:
    # all 200 T1 attempts were rejected before this kind had a dial).
    assert dial_for("nist-detail") == "B2"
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
    def __init__(self, frame: list[DocumentName]) -> None:
        self.frame = frame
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

    def frame_names(self, url: str) -> list[DocumentName]:
        return [name for name in self.frame if name.label not in url]

    def search(self, query: str) -> list[DocumentName]:
        self.queries.append(query)
        return []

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
    shared = Named([NAME])
    log: list[Record] = []
    # The only candidate's name is already in the frame, so the row cannot be filled.
    try:
        draw("seed", {"T1": ("osti",)}, shared, write, log.append)
    except Exception as error:
        assert type(error).__name__ == "PoolError"
    else:
        raise AssertionError("a shared name was kept")
    assert log[-1]["reason"] == "document name is not unique"
    assert shared.queries == []
    unique = Named([])
    tasks = draw("seed", {"T1": ("osti",)}, unique, write, lambda _: None)
    assert tasks[0]["gold"] == "cobalt"
    assert tasks[0]["question"] == LABEL
    assert unique.queries == []


def test_a_reject_inside_the_generator_is_a_row_rejection() -> None:
    class Boom:
        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            raise Reject("product sitemap refused")
            yield Candidate("https://shop.example/a", "page")

        def check(self, url: str) -> None:
            return None

        def capture(self, *args: object, **kwargs: object) -> tuple[str, Record]:
            raise AssertionError("capture ran")

        def kept(self, task: Record) -> None:
            return None

    log: list[Record] = []
    try:
        draw("seed", {"W1": ("shop",)}, Boom(), write, log.append)
    except Exception as error:
        assert type(error).__name__ == "PoolError"
        assert "W1" in str(error)
    else:
        raise AssertionError("the draw aborted without a row error")
    assert log[0]["decision"] == "rejected"
    assert log[0]["reason"] == "product sitemap refused"


def test_a_row_that_cannot_fill_stops_at_the_attempt_cap() -> None:
    class Endless:
        def __init__(self) -> None:
            self.attempts = 0

        def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
            number = 0
            while True:
                number += 1
                yield Candidate(f"https://shop.example/{number}", "page")

        def check(self, url: str) -> None:
            return None

        def capture(
            self, row: str, n: int, c: Candidate, rng: random.Random, *, tier: str | None = None
        ) -> tuple[str, Record]:
            self.attempts += 1
            raise Reject("multi-variant page")

        def kept(self, task: Record) -> None:
            return None

    source = Endless()
    try:
        draw("seed", {"W1": ("shop",)}, source, write, lambda _event: None)
    except Exception as error:
        assert type(error).__name__ == "PoolError"
        assert "W1 attempt limit exceeded" in str(error)
    else:
        raise AssertionError("the row did not stop")
    assert source.attempts == 200


def test_a_t1_table_fact_uses_script_comparison(tmp_path: Path) -> None:
    task = Task(
        id="T1-01",
        row="T1",
        url="https://data.example/rows.csv",
        question="In Tile notes (Example Press, 1999), what is the marker?",
        gold="42",
        locator="row 9",
        valid_as_of=date(2030, 1, 1),
        source_row="B3",
    )

    class Boom:
        def model_json(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("a grader was called")

    decision = decide(task, "42", Boom(), tmp_path)  # type: ignore[arg-type]
    assert decision.outcome == "CORRECT"
    assert decision.script == "CORRECT"


def test_an_index_name_beats_pdf_metadata() -> None:
    # PDF evidence carries no name of its own, so the metadata must not stand in for one: the
    # index record names the document and the metadata fills only what the record omits.
    pdf = index_name(
        {"blocks": ["text"]},
        {"title": "Microsoft Word - Tile notes", "publisher": "Word", "year": "2010"},
    )
    record = Candidate(
        "https://reports.example/1.pdf", "pdf", "", "", "Index title", "Index Press", "2001"
    )
    assert document_name(pdf, record) == DocumentName("Index title", "Index Press", "2001")
    bare = Candidate("https://reports.example/2.pdf", "pdf")
    filled = index_name(
        {"blocks": ["text"]}, {"title": "Tile notes", "publisher": "Example Press", "year": "1999"}
    )
    assert document_name(filled, bare) == DocumentName("Tile notes", "Example Press", "1999")
    partial = Candidate("https://reports.example/3.pdf", "pdf", "", "", "Index title", "", "2001")
    assert document_name(pdf, partial) == DocumentName("Index title", "Word", "2001")


def test_w2_gets_a_longer_attempt_cap_than_the_other_rows() -> None:
    assert _attempt_cap("W2") == 400
    assert _attempt_cap("W1") == _attempt_cap("R1") == 200
