"""Grading an agent's proposed official page whose transfer or render fails.

A failed transfer or render may recover, so grading retries it twice, 30 seconds apart. If it
still fails, the graders judge the URL without a title or heading and the grade row records the
failed capture for the published audit. A request quota still stops grading for a resume.
"""

import json
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from evals.capability import capture, network
from evals.capability.grade import grade_runs
from evals.capability.grade_model import Headings
from evals.capability.network import DownloadFailed, Network, Page, PoolError, QuotaError, Rules
from evals.capability.pools import LiveSource
from evals.capability.tasks import Record, Task
from playwright.async_api import TimeoutError

OFFICIAL = "https://quarry.example.test/doc"
PROPOSED = "https://invented-host.example.test/birch"
TASK = Task.model_validate(
    {
        "id": "C1-01",
        "row": "C1",
        "url": OFFICIAL,
        "question": "Which page documents birch in invented-lib? Give its URL.",
        "gold": OFFICIAL,
        "locator": "char 0",
        "valid_as_of": "2024-01-01",
        "title": "Trees",
        "heading": "Birch",
    }
)
RUN = {
    "id": TASK.id,
    "row": TASK.row,
    "arm": "cc_hearth",
    "pass": 1,
    "valid": True,
    "budget_hit": False,
    "call_failed": False,
    "answer": f"ANSWER: {PROPOSED}",
    "calls": [],
}


DIAGNOSTIC = "render failed: TimeoutError: Page.goto: Timeout 60000ms exceeded."


def never_renders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Headings, AsyncMock]:
    """The sampler's live heading capture, with a Chromium whose navigation always times out."""
    cause = TimeoutError("Page.goto: Timeout 60000ms exceeded.\nCall log: private details")
    browser = AsyncMock()
    browser.new_browser_cdp_session.return_value.on = Mock()
    goto = browser.new_context.return_value.new_page.return_value.goto
    goto.side_effect = cause
    pw = MagicMock()
    pw.return_value.__aenter__.return_value.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setattr(capture, "async_playwright", pw)
    monkeypatch.setattr(Network, "get", lambda self, url, **kwargs: Page(url, 200, {}, b"<p>x</p>"))
    net = Network(tmp_path / "capture", Rules((), frozenset()))
    return LiveSource(net, date(2030, 1, 1)).headings, goto


def grade(
    tmp_path: Path, outcomes: list[Exception | dict[str, str]]
) -> tuple[Record, list[Record], list[float], int]:
    shown: list[Record] = []
    pauses: list[float] = []
    attempts = 0

    def graders(vendor: str, prompt: str, runtime: Path) -> str:
        shown.append(json.loads(prompt.splitlines()[-1]))
        return '{"grade":"INCORRECT","cause_correct":null}'

    def headings(url: str) -> dict[str, str]:
        nonlocal attempts
        assert url == PROPOSED
        outcome = outcomes[min(attempts, len(outcomes) - 1)]
        attempts += 1
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    grades, queue = grade_runs(
        {TASK.id: TASK}, [RUN], graders, tmp_path, headings, sleep=pauses.append
    )
    assert not queue
    return grades[0], shown, pauses, attempts


def test_failed_transfer_is_retried_then_graded_without_a_title_and_marked(
    tmp_path: Path,
) -> None:
    row, shown, pauses, attempts = grade(
        tmp_path, [DownloadFailed("HTTP 503; pause and retry with the same seed")]
    )
    assert (attempts, pauses) == (3, [30.0, 30.0])
    assert row["outcome"] == "WRONG" and row["heading_capture"] == "failed"
    assert len(shown) == 2
    for data in shown:
        assert data["answered_page"] == {"url": PROPOSED, "title": None, "heading": None}
        assert "heading_capture" not in data


def test_transfer_that_recovers_on_the_second_attempt_is_used(tmp_path: Path) -> None:
    captured = {"title": "Oak", "heading": "Oak"}
    row, shown, pauses, attempts = grade(
        tmp_path, [DownloadFailed("HTTP transfer failed; pause and retry"), captured]
    )
    assert (attempts, pauses) == (2, [30.0])
    assert "heading_capture" not in row
    assert all(data["answered_page"] == {"url": PROPOSED, **captured} for data in shown)


def test_a_request_quota_still_stops_grading(tmp_path: Path) -> None:
    with pytest.raises(QuotaError):
        grade(tmp_path, [QuotaError("HTTP 429; pause before resuming the same draw")])


def test_proposed_page_that_never_renders_is_retried_then_graded_and_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    headings, goto = never_renders(tmp_path, monkeypatch)
    pauses: list[float] = []

    def graders(vendor: str, prompt: str, runtime: Path) -> str:
        data = json.loads(prompt.splitlines()[-1])
        assert data["answered_page"] == {"url": PROPOSED, "title": None, "heading": None}
        return '{"grade":"INCORRECT","cause_correct":null}'

    grades, _ = grade_runs({TASK.id: TASK}, [RUN], graders, tmp_path, headings, sleep=pauses.append)
    assert (goto.await_count, pauses) == (3, [30.0, 30.0])
    assert grades[0]["outcome"] == "WRONG" and grades[0]["heading_capture"] == "failed"


def test_a_candidates_own_failed_render_still_pauses_the_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    never_renders(tmp_path, monkeypatch)
    net = Network(tmp_path / "draw", Rules((), frozenset()))
    initial = Page(PROPOSED, 200, {}, b"<p>x</p>")
    with pytest.raises(PoolError) as caught:
        capture.webpage(net, PROPOSED, comparison=initial)
    assert isinstance(caught.value, network.RenderFailed)
    assert not isinstance(caught.value, DownloadFailed) and str(caught.value) == DIAGNOSTIC
    # The candidate's page goes to a person, which stops the draw on that slot.
    with pytest.raises(PoolError, match="ordinary logged-out observation"):
        LiveSource(net, date(2030, 1, 1))._snap(PROPOSED, False, comparison=initial)
