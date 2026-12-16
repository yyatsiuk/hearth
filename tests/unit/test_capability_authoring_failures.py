"""Vendor and disk faults pause the draw; reply and isolation failures reject the candidate.

In the 2026-12-07 pilot draw, seven RFCs that had qualified as long pages were rejected with
"invalid authoring call: gpt rate limit". A quota running out says nothing about the page, so
rejecting it dropped qualified pages from the frame whenever a vendor limit was hit.
"""

import json
import random
from pathlib import Path
from typing import Any

import pytest
from evals.capability import authors, invalid
from evals.capability.invalid import InvalidRun
from evals.capability.network import PoolError, Reject


def _failing(monkeypatch: pytest.MonkeyPatch, error: InvalidRun) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(authors, "_prepare", fail)


def _prepare(tmp_path: Path) -> object:
    return authors.prepare(
        "B4",
        1,
        "https://pages.example/long",
        {"blocks": ["text"]},
        random.Random(1),
        invoke=lambda *a: "",
        runtime=tmp_path,
    )


@pytest.mark.parametrize(
    "error",
    [
        InvalidRun("vendor", "gpt rate limit", cause="vendor"),
        InvalidRun("vendor", "claude server error", cause="vendor"),
        InvalidRun("login", "ChatGPT subscription login missing or invalid"),
        InvalidRun("disk", "local storage or file descriptor limit reached"),
    ],
)
def test_a_fault_outside_the_reply_pauses_the_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: InvalidRun
) -> None:
    _failing(monkeypatch, error)
    with pytest.raises(PoolError, match="pause before resuming the same draw") as caught:
        _prepare(tmp_path)
    assert not isinstance(caught.value, Reject)


@pytest.mark.parametrize(
    "error",
    [
        InvalidRun("response", "model response failed JSON or role validation"),
        # A page's text can bait a tool-free role into a tool call.
        InvalidRun("isolation", "unexpected no-tool catalog or non-zero tool calls"),
    ],
)
def test_a_reply_or_isolation_failure_rejects_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: InvalidRun
) -> None:
    _failing(monkeypatch, error)
    with pytest.raises(Reject, match="invalid authoring call"):
        _prepare(tmp_path)


def _client_failure(events: list[dict[str, Any]], code: int) -> Any:
    def invoke(vendor: str, prompt: str, runtime: Path) -> str:
        invalid.check_vendor(vendor, events, code, False)
        pytest.fail("the client failure was accepted")

    return invoke


def _author(tmp_path: Path, invoke: Any) -> object:
    return authors.prepare(
        "B4",
        1,
        "https://pages.example/long",
        {"blocks": ["text"], "locator": "char 0", "valid_as_of": "2030-01-01"},
        random.Random(1),
        invoke=invoke,
        runtime=tmp_path,
    )


@pytest.mark.parametrize(
    ("events", "code"),
    [
        # A nonzero exit whose error matches no vendor pattern may be an outage worded
        # differently; rejecting it would drop a qualified page from the sample.
        ([{"type": "error", "message": "socket hang up"}], 1),
        ([], 1),
    ],
)
def test_an_unclassified_client_failure_pauses_the_draw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, events: list[dict[str, Any]], code: int
) -> None:
    monkeypatch.setattr(invalid.time, "sleep", lambda _s: None)
    with pytest.raises(PoolError, match="pause before resuming the same draw") as caught:
        _author(tmp_path, _client_failure(events, code))
    assert not isinstance(caught.value, Reject)
    # The runner's view of the failure is unchanged: a harness cause that carries its tag.
    cause = caught.value.__cause__
    assert isinstance(cause, InvalidRun)
    assert (cause.step, cause.cause, cause.tag) == ("vendor", "harness", "unclassified")
    rows = [
        json.loads(line)
        for line in (tmp_path / "invalid-runs.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [r["cause"] for r in rows] == ["harness", "harness"]


@pytest.mark.parametrize(
    ("message", "tag"),
    [
        ("prompt is too long: 250000 tokens > 200000 maximum", "prompt_too_long"),
        ("the request was blocked by the content policy", "content_policy"),
        ("invalid_prompt: the prompt was flagged", "invalid_prompt"),
    ],
)
def test_a_client_failure_the_prompt_caused_rejects_the_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, message: str, tag: str
) -> None:
    monkeypatch.setattr(invalid.time, "sleep", lambda _s: None)
    with pytest.raises(Reject, match="invalid authoring call") as caught:
        _author(tmp_path, _client_failure([{"type": "error", "message": message}], 1))
    cause = caught.value.__cause__
    assert isinstance(cause, InvalidRun) and cause.tag == tag
