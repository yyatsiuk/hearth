"""R3 draws a single field from a synthetic scan. Every model call is a fixture."""

import json
import random
from datetime import UTC, datetime
from pathlib import Path

import pytest
from evals.capability import authors, capture, refresh, tasks
from evals.capability.held_readers import ReplyBook, reading
from evals.capability.network import Network, Reject, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Record, Task
from PIL import Image, ImageDraw
from reportlab.pdfgen.canvas import Canvas

WHEN = datetime(2026, 12, 13, tzinfo=UTC)
URL = "https://archive.example/item.pdf"
QUESTION = "Which code identifies the parcel?"
VALUE = "KX-204"
OCR = "unreliable transcription " * 30


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LiveSource:
    pdf = tmp_path / "fixture.pdf"
    image = Image.new("RGB", (300, 120), "white")
    ImageDraw.Draw(image).text((10, 20), f"Parcel code {VALUE}", fill="black")
    canvas = Canvas(str(pdf), pagesize=image.size)
    canvas.drawInlineImage(image, 0, 0)
    canvas.showPage()
    canvas.save()
    net = Network(tmp_path, Rules((), frozenset()), clock=lambda: WHEN)
    monkeypatch.setattr(net, "pdf", lambda url, fresh: pdf)
    monkeypatch.setattr(capture, "pdf_text", lambda path, *, born_digital: [""])
    live = LiveSource(net, WHEN)
    live.ocr = lambda path: OCR
    return live


class Models:
    def __init__(self) -> None:
        self.draft: Record = {"question": QUESTION, "gold": VALUE}
        self.replies = {"claude": VALUE, "grok": VALUE}
        self.images: list[tuple[str, tasks.ImagePrompt]] = []
        self.memory: list[str] = []

    def __call__(self, vendor: str, prompt: tasks.Prompt, runtime: Path) -> str:
        if isinstance(prompt, str):
            assert prompt.startswith(authors.MEMORY)
            self.memory.append(prompt)
            return "I do not know"
        self.images.append((vendor, prompt))
        if len(self.images) == 1:
            return json.dumps(self.draft)
        value = self.replies[vendor]
        return json.dumps({"gold": value} if value else {})


def draw(source: LiveSource, models: Models) -> Task:
    rng = random.Random(1)
    url, evidence = source.capture("R3", 1, Candidate(URL, "pdf", "Catalog"), rng)
    record = authors.prepare("R3", 1, url, evidence, rng, invoke=models, runtime=source.net.root)
    source.kept(record)
    return Task.model_validate(record)


def test_long_ocr_never_becomes_the_reference_and_two_blind_readers_see_the_png(
    source: LiveSource, tmp_path: Path
) -> None:
    models = Models()
    task = draw(source, models)
    assert task.forms == (VALUE,) and task.page == 1 and task.locator == "page 1"
    assert QUESTION in task.question and URL in task.question and "page 1" in task.question
    assert len(models.images) == 3
    assert sorted(vendor for vendor, _ in models.images[1:]) == ["claude", "grok"]
    page = next(tmp_path.glob("scans/*/page.png")).read_bytes()
    assert page.startswith(b"\x89PNG")
    assert all(p.png == page and OCR not in p.text for _, p in models.images)
    for _, reader in models.images[1:]:
        assert QUESTION in reader.text and VALUE not in reader.text
    assert len(models.memory) == 2 and all(VALUE not in p for p in models.memory)
    assert OCR not in task.model_dump_json() and "page.png" not in task.model_dump_json()


@pytest.mark.parametrize(
    ("claude", "grok"),
    [(VALUE, "other"), ("other", VALUE), ("other", "other"), (VALUE, "")],
    ids=["grok-disagrees", "claude-disagrees", "writer-disagrees", "abstention"],
)
def test_neither_ocr_nor_one_reader_nor_two_readers_against_the_author_can_pass(
    source: LiveSource, claude: str, grok: str
) -> None:
    source.ocr = lambda path: f"Parcel code {VALUE}"
    models = Models()
    models.replies = {"claude": claude, "grok": grok}
    with pytest.raises(Reject, match="image"):
        draw(source, models)
    assert not models.memory


@pytest.mark.parametrize(
    "draft",
    [
        {"gold": "x" * 501},
        {"gold": "x" * 81},
        {"gold": "word " * 11},
        {"gold": "  "},
        {"gold": "Catalog"},
        {"question": "Q" * 200 + "?"},
        {"question": QUESTION + " What year?"},
        {"question": f"Is the code {VALUE}?"},
        {"question": "What does the scanned page show?"},
        {"accepted": ["unconfirmed"]},
    ],
)
def test_invalid_field_is_rejected_before_task_validation(
    source: LiveSource, draft: Record
) -> None:
    source.ocr = lambda path: "short transcript"
    models = Models()
    models.draft.update(draft)
    with pytest.raises(Reject, match="fact"):
        draw(source, models)
    assert len(models.images) == 1


def test_rejects_an_answer_in_a_short_text_layer_even_on_a_late_page(
    source: LiveSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    source.ocr = lambda path: VALUE
    pages = ["x" * 48] * 300 + ["label kx-\n204"]
    monkeypatch.setattr(capture, "pdf_text", lambda path, *, born_digital: pages)
    with pytest.raises(Reject, match="text layer"):
        draw(source, Models())


def test_refresh_keeps_the_captured_image_for_a_held_reader_and_rechecks_the_text_layer(
    source: LiveSource, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    models = Models()
    task = draw(source, models)
    frozen = {task.id: task}
    book = ReplyBook(tmp_path / "readers.jsonl", "fixture")
    held = reading(models, book, frozenset({"grok"}))
    pending = refresh.check(frozen, source.refresh, held, tmp_path, "before", clock=lambda: WHEN)
    assert pending[0]["status"] == "pending"
    calls = len(models.images)
    models.replies["grok"] = "different"
    result = refresh.finish(
        frozen, json.loads(json.dumps(pending)), reading(models, book), tmp_path
    )
    assert result[0]["status"] == "unverified"
    assert len(models.images) == calls + 1 and models.images[-1][0] == "grok"
    assert models.images[-1][1].png == models.images[-2][1].png
    monkeypatch.setattr(capture, "pdf_text", lambda path, *, born_digital: [VALUE])
    models.replies["grok"] = VALUE
    result = refresh.check(frozen, source.refresh, models, tmp_path, "after", clock=lambda: WHEN)
    assert result[0]["status"] == "unverified" and "text layer" in result[0]["reason"]
