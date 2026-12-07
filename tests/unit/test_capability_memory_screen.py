"""The draw's memory screen replaces a task only when both tool-free answers are correct.

A tool-free answer that names a denied or unresolvable official-page URL is not a correct
recall. Its page cannot be captured, so it is judged with an empty title and heading and the
task stays in the sample instead of the candidate being thrown away.
"""

import json
import random
from pathlib import Path

import pytest
from evals.capability.authors import CHECK, MEMORY, WRITER, prepare
from evals.capability.network import DownloadFailed, PoolError, Reject
from evals.capability.tasks import Record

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


def screen(tmp_path: Path, headings_error: Exception) -> tuple[Record, list[Record]]:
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

    def headings(url: str) -> dict[str, str]:
        raise headings_error

    task = prepare(
        "C1",
        1,
        OFFICIAL,
        EVIDENCE,
        random.Random(3),
        invoke=model,
        runtime=tmp_path,
        headings=headings,
    )
    return task, graded


@pytest.mark.parametrize("reason", ["unresolved address", "machine policy", "nonpublic address"])
def test_tool_free_answer_naming_an_uncapturable_url_keeps_the_task(
    tmp_path: Path, reason: str
) -> None:
    task, graded = screen(tmp_path, Reject(reason))
    assert task["gold"] == OFFICIAL
    assert len(graded) == 2
    assert all(
        data["answered_page"] == {"url": GUESS, "title": None, "heading": None} for data in graded
    )


def test_a_transient_capture_failure_still_pauses_the_draw(tmp_path: Path) -> None:
    with pytest.raises(PoolError, match="pause"):
        screen(tmp_path, DownloadFailed("HTTP 503; pause and retry with the same seed"))
