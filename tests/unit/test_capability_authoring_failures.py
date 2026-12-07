"""Vendor and disk faults pause the draw; reply and isolation failures reject the candidate.

In the 2026-12-07 pilot draw, seven RFCs that had qualified as long pages were rejected with
"invalid authoring call: gpt rate limit". A quota running out says nothing about the page, so
rejecting it dropped qualified pages from the frame whenever a vendor limit was hit.
"""

import random
from pathlib import Path
from typing import Any

import pytest
from evals.capability import authors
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
