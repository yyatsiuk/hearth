"""A task is valid as of the day its evidence was observed, not the day the draw ran.

The pilot cache was captured on 2026-12-07 and the pilot draw replays it on 2026-12-10. Stamping
the clock's date put the later day on evidence observed earlier, and a draw resumed on another
day stamped its tasks differently from an uninterrupted one. The cache now records when each
reply, render and file was fetched; a recheck fetches afresh and so still carries its own day.
"""

import json
import os
import random
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evals.capability import network, refresh
from evals.capability.network import Network, PoolError, Rules
from evals.capability.overlap import key
from evals.capability.pools import LiveSource
from evals.capability.pools_index import Candidate
from evals.capability.tasks import Task

from tests.unit.test_capability_stop_replies import Handler, Reply, Server

RECORDS = "https://registry.example/pypi/tiles/json"
RELEASES = "https://api.github.com/repos/tiles/tiles/releases?per_page=100&page="
ARTICLE = "https://draw.example/article"
FIRST_RELEASE = date(2020, 1, 6)


def _at(day: str) -> Callable[[], datetime]:
    return lambda: datetime.fromisoformat(day + "T12:00:00+00:00")


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], Server]:
    def install(handler: Handler) -> Server:
        server = Server(handler)
        monkeypatch.setattr(network.subprocess, "run", server)
        monkeypatch.setattr(network.time, "sleep", lambda _s: None)
        monkeypatch.setattr(
            network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.215.14", 443))]
        )
        return server

    return install


def _weekly(n: int) -> str:
    return (FIRST_RELEASE + timedelta(days=7 * n)).isoformat()


def _pypi(_url: str, _n: int) -> Reply:
    # One upload a week from 2020 to 2024: every 90-365 day window holds at least three.
    uploads = {f"1.{n}": [{"upload_time_iso_8601": f"{_weekly(n)}T10:00:00Z"}] for n in range(210)}
    return 200, {"content-type": "application/json"}, json.dumps({"releases": uploads}).encode()


def _source(root: Path, clock: Callable[[], datetime] | None = None) -> LiveSource:
    net = Network(root, Rules((), frozenset()))
    if clock is not None:
        net.clock = clock
    return LiveSource(net, datetime(2024, 3, 1, tzinfo=UTC))


def _capture_b6(source: LiveSource) -> dict[str, Any]:
    _, evidence = source.capture("B6", 1, Candidate(RECORDS, "pypi", "tiles"), random.Random(4))
    return evidence


def test_a_resumed_draw_dates_cached_evidence_by_its_fetch_day(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    server = serve(_pypi)
    first = _capture_b6(_source(tmp_path, _at("2024-03-05")))
    assert first["valid_as_of"] == "2024-03-05"
    # Three days later the resumed draw replays the cached record and dates it the same way.
    resumed = _capture_b6(_source(tmp_path, _at("2024-03-08")))
    assert resumed == first
    assert server.urls == [RECORDS]


def test_a_cache_entry_without_a_recorded_fetch_time_uses_its_file_time(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    # Entries cached before fetch times were recorded hold only [status, headers]. The file was
    # written when the reply arrived, so its modification time is the fetch time.
    serve(_pypi)
    _capture_b6(_source(tmp_path))
    (meta,) = (tmp_path / "http").glob("*.json")
    status, headers, *_ = json.loads(meta.read_text(encoding="utf-8"))
    meta.write_text(json.dumps([status, headers]), encoding="utf-8")
    written = datetime(2023, 7, 1, 18, 30, tzinfo=UTC).timestamp()
    os.utime(meta, (written, written))
    assert _capture_b6(_source(tmp_path))["valid_as_of"] == "2023-07-01"


def _github(fail_page_two: list[bool]) -> Handler:
    def answer(url: str, _n: int) -> Reply:
        page = int(url.rsplit("=", 1)[1])
        if page == 2 and fail_page_two[0]:
            return 503, {}, b""
        numbers = range(100) if page == 1 else range(100, 105)
        # A release every two weeks from 2020 to 2024, each naming its own token.
        releases = [
            {"tag_name": f"v{n}", "published_at": f"{_weekly(2 * n)}T09:00:00Z", "body": f"`k{n}`"}
            for n in numbers
        ]
        return 200, {"content-type": "application/json"}, json.dumps(releases).encode()

    return answer


def test_evidence_fetched_on_several_days_takes_the_latest(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    failing = [True]
    serve(_github(failing))
    repo = Candidate("https://code.example/tiles/tiles", "github", "tiles/tiles")
    with pytest.raises(PoolError):
        _source(tmp_path, _at("2024-03-05")).capture("B6", 1, repo, random.Random(2))
    failing[0] = False
    _, evidence = _source(tmp_path, _at("2024-03-06")).capture("B6", 1, repo, random.Random(2))
    assert evidence["valid_as_of"] == "2024-03-06"
    _, resumed = _source(tmp_path, _at("2024-03-09")).capture("B6", 1, repo, random.Random(2))
    assert resumed == evidence


def test_a_manual_observation_is_valid_as_of_its_capture(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    # The page never answered, so the person's logged-out observation is the evidence.
    serve(lambda _url, _n: (503, {}, b""))
    manual = tmp_path / "manual"
    manual.mkdir()
    name = key(ARTICLE).hex()
    request = {"url": ARTICLE, "requested_at": "2024-01-31T20:00:00+00:00"}
    (manual / f"{name}.pending.json").write_text(
        json.dumps(request | {"reason": "HTTP 503"}), encoding="utf-8"
    )
    text = "The invented bridge opened in 1931 and carries four lanes of traffic."
    observation = {"url": ARTICLE, "captured_at": "2024-02-01T09:00:00+00:00"}
    observation |= {"outcome": "readable", "text": text, "title": "Bridge"}
    (manual / f"{name}.json").write_text(json.dumps(observation), encoding="utf-8")
    source = _source(tmp_path, _at("2024-03-08"))
    _, evidence = source.capture("A2", 1, Candidate(ARTICLE), random.Random(1))
    assert evidence["manual_gold"] and evidence["valid_as_of"] == "2024-02-01"


def test_a_recheck_fetches_afresh_and_passes_the_same_day_gold_check(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    server = serve(_pypi)
    drawn = _source(tmp_path, _at("2024-03-05"))
    url, evidence = drawn.capture("B6", 1, Candidate(RECORDS, "pypi", "tiles"), random.Random(4))
    task = Task(
        id="B6-01",
        row="B6",
        url=url,
        question=evidence["question"],
        gold=evidence["answer"],
        locator=evidence["locator"],
        valid_as_of=evidence["valid_as_of"],
    )
    drawn.kept(task.model_dump(mode="json"))
    # The recheck runs with the real clock: its capture must be from today's UTC date, even
    # though every reply it needs is in the cache from 2024.
    source = _source(tmp_path)
    fresh = source.refresh(task.model_dump(mode="json"))
    assert fresh["valid_as_of"] == datetime.now(UTC).date().isoformat()

    def no_model(*_args: Any) -> str:
        raise AssertionError("typed gold needs no model")

    (record,) = refresh.check({task.id: task}, source.refresh, no_model, tmp_path, "before")
    assert record["status"] == "valid"
    assert server.urls == [RECORDS] * 3
