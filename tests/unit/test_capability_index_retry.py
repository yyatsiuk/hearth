"""Index requests are asked three times before a timeout or failed transfer pauses the draw."""

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from evals.capability import pools_index
from evals.capability.network import DownloadFailed, Network, Page, Reject, Rules
from evals.capability.pools_index import Index


def _index(tmp_path: Path, replies: list[Any], monkeypatch: pytest.MonkeyPatch) -> Index:
    index = Index(Network(tmp_path, Rules((), frozenset())), date(2030, 1, 1))
    waits: list[float] = []
    monkeypatch.setattr(pools_index, "sleep", waits.append)

    def get(url: str, **_kw: Any) -> Page:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(index.net, "get", get)
    index.waits = waits  # type: ignore[attr-defined]
    return index


def _ok() -> Page:
    return Page("https://catalogue.example/api", 200, {}, b'{"result": {"count": 3}}')


def test_a_timeout_is_asked_again_and_the_third_reply_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    timeout = Reject("transfer failed while online (curl exit 28)")
    index = _index(tmp_path, [timeout, DownloadFailed("HTTP 502"), _ok()], monkeypatch)
    assert index.api("https://catalogue.example/api") == {"result": {"count": 3}}
    assert index.waits == [10.0, 30.0]  # type: ignore[attr-defined]


def test_three_failures_still_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    timeout = Reject("transfer failed while online (curl exit 28)")
    index = _index(tmp_path, [timeout, timeout, timeout], monkeypatch)
    with pytest.raises(Reject, match="curl exit 28"):
        index.api("https://catalogue.example/api")


def test_an_unresolved_address_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = _index(tmp_path, [Reject("unresolved address"), _ok()], monkeypatch)
    with pytest.raises(Reject, match="unresolved"):
        index.api("https://catalogue.example/api")
    assert index.waits == []  # type: ignore[attr-defined]
