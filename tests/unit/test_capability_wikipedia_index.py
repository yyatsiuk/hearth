"""Benchmark 2's B4 frame: Wikipedia's longest articles, from the MediaWiki API's long-page list.

Benchmark 1's B4 frames (RFC, W3C and man7) held about 43 pages of 200,000 or more visible
characters in about 11,000, and benchmark 1 used 10 of them (calibrate_hard.py, 2026-12-10).
"""

import json
import random
import subprocess
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
from evals.capability import network, pools_index
from evals.capability.network import Network, PoolError, Rules
from evals.capability.pools_index import WIKIPEDIA_AGENT, Index

API = "https://en.wikipedia.org/w/api.php"
DAY = date(2030, 1, 1)
FIRST = {
    "action": "query",
    "list": "querypage",
    "qppage": "Longpages",
    "qplimit": "500",
    "format": "json",
}
# Invented titles in API order, one reply per batch; the ns 1 entry is a talk page.
BATCHES = [
    [("Alpha beta", 0), ("Talk thing", 1), ("AC/DC (band)", 0)],
    [("What? 100%", 0), ("Ünïcode", 0), ("Sixth", 0)],
    [("Never asked", 0)],
]


def reply(number: int) -> dict[str, Any]:
    results = [{"value": "900000", "ns": ns, "title": t} for t, ns in BATCHES[number]]
    more = {"continue": {"qpoffset": 3 * (number + 1), "continue": "-||"}}
    return {"query": {"querypage": {"name": "Longpages", "results": results}}} | (
        more if number + 1 < len(BATCHES) else {}
    )


def fake_curl(monkeypatch: pytest.MonkeyPatch, answer: Any = reply) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        query = dict(parse_qsl(urlsplit(argv[-1]).query))
        number = int(query.get("qpoffset", 0)) // 3
        Path(argv[argv.index("-o") + 1]).write_text(json.dumps(answer(number)), encoding="utf-8")
        Path(argv[argv.index("-D") + 1]).write_text(
            "HTTP/2 200\r\ncontent-type: application/json\r\n", encoding="utf-8"
        )
        return subprocess.CompletedProcess(argv, 0, stdout="200", stderr="")

    monkeypatch.setattr(network.subprocess, "run", run)
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("185.15.59.224", 443))]
    )
    return calls


def test_the_frame_lists_articles_with_a_descriptive_agent_and_replays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pools_index, "WIKIPEDIA_TITLES", 4)
    calls = fake_curl(monkeypatch)
    index = Index(Network(tmp_path, Rules((), frozenset())), DAY)
    urls = [c.url for c in index.wikipedia]
    assert urls == [
        "https://en.wikipedia.org/wiki/Alpha_beta",
        "https://en.wikipedia.org/wiki/AC/DC_(band)",
        "https://en.wikipedia.org/wiki/What%3F_100%25",
        "https://en.wikipedia.org/wiki/%C3%9Cn%C3%AFcode",
    ]
    # Two requests: the cap was reached inside the second batch, so the third is never asked.
    sent = [dict(parse_qsl(urlsplit(argv[-1]).query)) for argv in calls]
    assert sent == [FIRST, FIRST | {"qpoffset": "3", "continue": "-||"}]
    assert all(urlsplit(argv[-1])._replace(query="").geturl() == API for argv in calls)
    for argv in calls:
        sent = [argv[i + 1] for i, a in enumerate(argv) if a == "-H"]
        assert "-A" not in argv and f"User-Agent: {WIKIPEDIA_AGENT}" in sent
    assert WIKIPEDIA_AGENT.startswith("CapabilityBenchmark/1.0 (")
    # The replies are the frame's snapshot: a resumed draw lists the same articles offline.
    monkeypatch.setattr(network.subprocess, "run", lambda *a, **k: pytest.fail("network"))
    again = Index(Network(tmp_path, Rules((), frozenset())), DAY)
    assert [c.url for c in again.wikipedia] == urls
    drawn = list(again.stream("wikipedia", random.Random(5)))
    assert sorted(c.url for c in drawn) == sorted(urls) and {c.kind for c in drawn} == {"page"}


def test_an_api_error_stops_the_draw_without_caching_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_curl(monkeypatch, lambda number: {"error": {"code": "invented"}})
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(PoolError, match="Wikipedia"):
        _ = Index(net, DAY).wikipedia
    assert not (tmp_path / "http").exists() or not any((tmp_path / "http").iterdir())
