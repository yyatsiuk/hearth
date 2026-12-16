"""A JSON index request names its format and never caches a reply that is not JSON.

OSTI.GOV's records API chooses JSON or XML by the Accept header. Without one, the same URL
answered XML once and JSON on the next request; with `Accept: application/json` it answered
HTTP 400 twice and then 200 (2026-12-07). A cached bad reply would be replayed on every resume,
so the draw could never recover from it.
"""

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from evals.capability import network
from evals.capability.network import Network, PoolError, Rules

URL = "https://records.example-index.org/api/v1/records?rows=1&page=7"


def _serve(
    monkeypatch: pytest.MonkeyPatch, replies: list[tuple[int, str, bytes]]
) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        status, kind, body = replies[len(calls)]
        calls.append(argv)
        Path(argv[argv.index("-o") + 1]).write_bytes(body)
        Path(argv[argv.index("-D") + 1]).write_text(
            f"HTTP/2 {status}\r\ncontent-type: {kind}\r\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(argv, 0, stdout=str(status), stderr="")

    monkeypatch.setattr(network.subprocess, "run", run)
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.215.14", 443))]
    )
    return calls


def _sent(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-H"]


def _cached(root: Path) -> list[Path]:
    return sorted((root / "http").glob("*")) if (root / "http").exists() else []


@pytest.mark.parametrize(
    "reply",
    [
        (200, "application/xml", b"<records><record/></records>"),
        (400, "text/html;charset=UTF-8", b"<html>Bad Request</html>"),
    ],
)
def test_a_reply_that_is_not_json_is_retried_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: tuple[int, str, bytes]
) -> None:
    calls = _serve(monkeypatch, [reply, (200, "application/json", b"[]")])
    net = Network(tmp_path, Rules.read(frozenset()))
    with pytest.raises(PoolError, match="retry with the same seed"):
        net.get(URL, expect_json=True)
    assert _cached(tmp_path) == []
    # The resumed draw asks again instead of replaying the bad reply.
    assert net.get(URL, expect_json=True).json() == []
    assert len(calls) == 2
    assert all("Accept: application/json" in _sent(argv) for argv in calls)


def test_a_json_reply_is_cached_apart_from_the_plain_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = json.dumps([{"osti_id": "1"}]).encode()
    calls = _serve(
        monkeypatch,
        [(200, "application/json", body), (200, "application/xml", b"<records/>")],
    )
    net = Network(tmp_path, Rules.read(frozenset()))
    assert net.get(URL, expect_json=True).body == body
    assert net.get(URL, expect_json=True).body == body
    assert len(calls) == 1
    # A request without the header is a different request, so it never replays the JSON copy.
    assert net.get(URL).body == b"<records/>"
    assert len(calls) == 2
    assert not any(h.lower().startswith("accept") for h in _sent(calls[1]))
