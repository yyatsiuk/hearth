"""The draw's memory screen replaces a task only when both tool-free answers are correct.

A tool-free answer that names a denied, unresolvable or unfetchable official-page URL is not
a demonstrated recall. Its page cannot be captured, so it is judged with an empty title and
heading and the task stays in the sample: the candidate is not thrown away and the draw does
not stop on a model's guess. Only the candidate's own downloads pause the draw.
"""

import json
import random
from pathlib import Path

import pytest
from evals.capability.authors import CHECK, MEMORY, WRITER, prepare
from evals.capability.grade_model import Headings
from evals.capability.network import DownloadFailed, QuotaError, Reject
from evals.capability.tasks import Record

from tests.unit.test_capability_proposed_page import never_renders

OFFICIAL = "https://docs.invented-lib.example.test/timber"
GUESS = "https://guessed-host.example.test/timber"
EVIDENCE = {
    "blocks": ["Timber grading covers knots and grain."],
    "locator": "char 0",
    "valid_as_of": "2024-01-01",
    "title": "Grading timber",
    "heading": "Timber",
    "library": "invented-lib",
    "answer": OFFICIAL,
}


def screen(
    tmp_path: Path, headings_error: Exception | None, headings: Headings | None = None
) -> tuple[Record, list[Record]]:
    graded: list[Record] = []

    def model(vendor: str, prompt: str, runtime: Path) -> str:
        if prompt.startswith(WRITER):
            question = "Which page documents timber grading in invented-lib? Give its URL."
            return json.dumps({"question": question, "gold": OFFICIAL})
        if prompt.startswith(CHECK):
            return '{"ok":true}'
        if prompt.startswith(MEMORY):
            return f"ANSWER: {GUESS}"
        graded.append(json.loads(prompt.splitlines()[-1]))
        return '{"grade":"INCORRECT","cause_correct":null}'

    def refused(url: str) -> dict[str, str]:
        assert headings_error is not None
        raise headings_error

    task = prepare(
        "C1",
        1,
        OFFICIAL,
        EVIDENCE,
        random.Random(3),
        invoke=model,
        runtime=tmp_path,
        headings=headings or refused,
    )
    return task, graded


@pytest.mark.parametrize(
    "error",
    [
        Reject("unresolved address"),
        Reject("machine policy"),
        Reject("nonpublic address"),
        DownloadFailed("HTTP 503; pause and retry with the same seed"),
        DownloadFailed("HTTP transfer failed; pause and retry with the same seed"),
    ],
    ids=["unresolved", "policy", "nonpublic", "server error", "transfer failed"],
)
def test_tool_free_answer_naming_an_uncapturable_url_keeps_the_task(
    tmp_path: Path, error: Exception
) -> None:
    task, graded = screen(tmp_path, error)
    assert task["gold"] == OFFICIAL
    assert len(graded) == 2
    assert all(
        data["answered_page"] == {"url": GUESS, "title": None, "heading": None} for data in graded
    )


def test_a_request_quota_still_pauses_the_draw(tmp_path: Path) -> None:
    with pytest.raises(QuotaError, match="pause"):
        screen(tmp_path, QuotaError("HTTP 429; pause before resuming the same draw"))


def test_tool_free_answer_naming_a_page_that_never_renders_keeps_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    headings, goto = never_renders(tmp_path, monkeypatch)
    task, graded = screen(tmp_path, None, headings)
    # One render for each of the two tool-free answers, with no retry.
    assert task["gold"] == OFFICIAL and goto.await_count == len(graded) == 2
    assert all(
        data["answered_page"] == {"url": GUESS, "title": None, "heading": None} for data in graded
    )
