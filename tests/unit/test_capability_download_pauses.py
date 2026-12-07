"""A candidate whose own download keeps failing is rejected after a bounded wait.

A 5xx, a timeout or a failed transfer on a candidate's own file paused the draw, and the driver
gave up after twelve resumes, so one file that kept failing halted the whole draw. Each such
pause is now recorded against the candidate beside the journal; after at least four pauses
spanning at least 30 minutes the draw rejects the candidate and moves on with the same seed.
"""

import random
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evals.capability import network, sample
from evals.capability.draw_pauses import KEPT_FAILING, DownloadPauses
from evals.capability.network import DownloadFailed, Network, PoolError, QuotaError, Reject, Rules
from evals.capability.pools import data_file
from evals.capability.pools_index import Candidate

from tests.unit.test_capability_stop_replies import Server

type Data = dict[str, Any]
FLAKY = "https://files.example/flaky.csv"
PLAN = {"B3": ("csv", "csv")}
START = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


class Files:
    """Invented B3 candidates; the first one's file fails with the given error."""

    def __init__(self, failure: Exception | None = None, *, broken_index: bool = False) -> None:
        self.failure = failure
        self.broken_index = broken_index
        self.captured: list[str] = []

    def stream(self, family: str, rng: random.Random) -> Iterator[Candidate]:
        if self.broken_index:
            raise DownloadFailed("HTTP 503; pause and retry with the same seed")
        yield Candidate(FLAKY, family)
        for number in rng.sample(range(500), 5):
            yield Candidate(f"https://files.example/{number}.csv", family)

    def check(self, url: str) -> None:
        pass

    def capture(self, row: str, n: int, c: Candidate, rng: random.Random) -> tuple[str, Data]:
        self.captured.append(c.url)
        if c.url == FLAKY and self.failure is not None:
            raise self.failure
        return c.url, {"blocks": [str(rng.randrange(1000))]}

    def kept(self, task: Data) -> None:
        pass


def write(row: str, n: int, url: str, evidence: Data, rng: random.Random) -> Data:
    return {"id": f"{row}-{n:02}", "row": row, "url": url, "gold": evidence["blocks"][0]}


class Driver:
    """Resumes one draw the way the pilot driver does: same seed, journal replayed."""

    def __init__(self, root: Path, source: Files) -> None:
        self.sidecar = root / "draw-pauses.jsonl"
        self.source = source
        self.journal: list[Data] = []

    def resume(self, minutes: float) -> list[Data]:
        clock = lambda: START + timedelta(minutes=minutes)  # noqa: E731
        return sample.draw(
            "pilot",
            PLAN,
            self.source,
            write,
            self.journal.append,
            restored=self.journal.copy(),
            pauses=DownloadPauses(self.sidecar, clock),
        )

    def pauses(self, *minutes: float) -> None:
        for at in minutes:
            with pytest.raises(DownloadFailed):
                self.resume(at)


def _failing() -> Files:
    return Files(DownloadFailed("HTTP 503; pause and retry with the same seed"))


def test_three_failures_are_still_a_pause(tmp_path: Path) -> None:
    driver = Driver(tmp_path, _failing())
    driver.pauses(0, 20, 40)
    assert driver.journal == []
    assert len(driver.sidecar.read_bytes().splitlines()) == 3


def test_four_failures_within_ten_minutes_are_still_a_pause(tmp_path: Path) -> None:
    driver = Driver(tmp_path, _failing())
    driver.pauses(0, 3, 6, 9)
    assert driver.journal == []


def test_four_failures_over_thirty_minutes_reject_the_candidate_and_the_draw_moves_on(
    tmp_path: Path,
) -> None:
    driver = Driver(tmp_path, _failing())
    driver.pauses(0, 10, 20)
    tasks = driver.resume(30)
    first = driver.journal[0]
    assert (first["attempt"], first["decision"], first["reason"]) == (1, "rejected", KEPT_FAILING)
    assert first["source_url"] == FLAKY
    # The same seeded draw, had the candidate been rejected outright, keeps the same tasks.
    outright: list[Data] = []
    uninterrupted = sample.draw("pilot", PLAN, Files(Reject(KEPT_FAILING)), write, outright.append)
    assert tasks == uninterrupted and driver.journal == outright
    assert FLAKY not in {t["url"] for t in tasks}
    # A later resume replays the rejection from the journal and never asks for the file again.
    replayed = Files(DownloadFailed("HTTP 503; pause and retry with the same seed"))
    later = Driver(tmp_path, replayed)
    later.journal = driver.journal.copy()
    assert later.resume(90) == tasks
    assert replayed.captured == []


@pytest.mark.parametrize(
    "failure",
    [
        QuotaError("HTTP 429; pause before resuming the same draw"),
        QuotaError("YouTube asked the run to pause; resume the same draw later"),
        PoolError("caption track answered HTTP 403; retry with the same seed"),
    ],
)
def test_quota_rate_limit_and_bot_check_pauses_never_count(
    tmp_path: Path, failure: Exception
) -> None:
    driver = Driver(tmp_path, Files(failure))
    for at in (0, 10, 20, 30, 40, 50):
        with pytest.raises(type(failure)):
            driver.resume(at)
    assert driver.journal == [] and not driver.sidecar.exists()


def test_an_index_failure_is_not_the_candidates_download(tmp_path: Path) -> None:
    driver = Driver(tmp_path, Files(broken_index=True))
    driver.pauses(0, 10, 20, 30, 40)
    assert not driver.sidecar.exists()


def _curl_exit(code: int) -> Callable[..., subprocess.CompletedProcess[str]]:
    def run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="")

    return run


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setattr(network.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        network.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.215.14", 443))]
    )
    return monkeypatch


@pytest.mark.parametrize("code", [7, 28, 56])  # refused connection, timeout, failed receive
def test_a_timeout_or_failed_transfer_is_a_download_failure(
    tmp_path: Path, offline: pytest.MonkeyPatch, code: int
) -> None:
    offline.setattr(network.subprocess, "run", _curl_exit(code))
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(DownloadFailed, match="pause and retry"):
        data_file(net, FLAKY, False)
    with pytest.raises(DownloadFailed, match="pause and retry"):
        net.pdf("https://files.example/report.pdf", False)


@pytest.mark.parametrize("status", [500, 503])
def test_a_server_error_is_a_download_failure_and_429_is_not(
    tmp_path: Path, offline: pytest.MonkeyPatch, status: int
) -> None:
    offline.setattr(network.subprocess, "run", Server(lambda _url, _n: (status, {}, b"")))
    with pytest.raises(DownloadFailed, match="pause and retry"):
        data_file(Network(tmp_path, Rules((), frozenset())), FLAKY, False)
    offline.setattr(network.subprocess, "run", Server(lambda _url, _n: (429, {}, b"")))
    with pytest.raises(QuotaError) as caught:
        data_file(Network(tmp_path, Rules((), frozenset())), FLAKY, False)
    assert not isinstance(caught.value, DownloadFailed)
