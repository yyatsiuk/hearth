"""A candidate whose own download keeps failing is rejected after a bounded wait.

A 5xx, a timeout or a failed transfer on a candidate's own file paused the draw, and the driver
gave up after twelve resumes, so one file that kept failing halted the whole draw. Each such
pause is now recorded against the candidate beside the journal; after at least four pauses
spanning at least 30 minutes the draw rejects the candidate and moves on with the same seed.

A candidate page that answers HTTP 429 is its own failed download too. Its render's 429 was stored
and replayed at every resume, and a quota pause is never counted, so the scored draw stalled on
one page for 90 minutes (2026-12-07). A provider's or index's 429 still pauses as a quota.
"""

import json
import random
import subprocess
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from evals.capability import capture, network, sample
from evals.capability.draw_pauses import B3_PAUSES, B3_SPAN, KEPT_FAILING, DownloadPauses
from evals.capability.network import (
    DownloadFailed,
    Network,
    Page,
    PoolError,
    QuotaError,
    Reject,
    Rules,
)
from evals.capability.pools import LiveSource, checked_file, data_file
from evals.capability.pools_index import Candidate, Index
from evals.neutral.sample import write_private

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

    def __init__(self, root: Path, source: sample.Source, plan: sample.Plan = PLAN) -> None:
        self.sidecar = root / "draw-pauses.jsonl"
        self.source = source
        self.plan = plan
        self.journal: list[Data] = []

    def resume(self, minutes: float) -> list[Data]:
        clock = lambda: START + timedelta(minutes=minutes)  # noqa: E731
        return sample.draw(
            "pilot",
            self.plan,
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
    offline.setattr(network, "reachable", lambda _ip, _port: True)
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


BUSY = "https://pages.example/busy"
CALM = "https://pages.example/calm"
FACT = "The invented quarry bridge opened in 1931 and spans 412 metres across the old pit."
RECORD = "https://registry.example/pypi/tiles/json"
LANDING = "https://docs.example/tiles/"


def network_server(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[str, int], tuple[int, dict[str, str], bytes]],
) -> Server:
    server = Server(handler)
    monkeypatch.setattr(network.subprocess, "run", server)
    return server


def _html(_url: str, _n: int) -> tuple[int, dict[str, str], bytes]:
    return 200, {"content-type": "text/html"}, b"<html><body><p>plain</p></body></html>"


def _chromium(monkeypatch: pytest.MonkeyPatch, busy: set[str]) -> list[str]:
    """Chromium replaced by a render that answers 429 for the busy pages; never a real browser.

    It stores its manifest as the real render does, so a later read finds the stored reply.
    """
    renders: list[str] = []

    async def render(
        net: Network, url: str, initial: Page, path: Path, proxy: str, fetched: datetime
    ) -> Data:
        renders.append(url)
        status = 429 if url in busy else 200
        snap = {
            "url": url,
            "status": status,
            "title": "Invented",
            "heading": "",
            "text": "Too Many Requests" if status == 429 else FACT,
            "plain": capture.plain_text(initial.body),
            "code": [],
            "links": [],
        }
        write_private(path.with_suffix(".json"), json.dumps(snap).encode())
        return snap

    monkeypatch.setattr(capture, "_render", render)
    monkeypatch.setattr(capture, "browser_proxy", lambda _rules: nullcontext("http://127.0.0.1:9"))
    return renders


def _source(root: Path, *, no_manual: bool = True) -> LiveSource:
    return LiveSource(Network(root, Rules((), frozenset())), date(2030, 1, 1), no_manual=no_manual)


def test_a_candidate_page_that_keeps_answering_429_is_rejected_after_thirty_minutes(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    server = network_server(offline, _html)
    renders = _chromium(offline, {BUSY})
    source = _source(tmp_path / "draw")
    offline.setattr(source, "stream", lambda _family, _rng: iter(map(Candidate, (BUSY, CALM))))
    driver = Driver(tmp_path, source, {"A2": ("shared",)})
    driver.pauses(0, 10, 20)
    tasks = driver.resume(30)
    first = driver.journal[0]
    assert (first["decision"], first["reason"], first["source_url"]) == (
        "rejected",
        KEPT_FAILING,
        BUSY,
    )
    assert [t["url"] for t in tasks] == [CALM]
    # Each resume rendered the page again instead of replaying its stored 429.
    assert renders.count(BUSY) == 4
    assert server.urls.count(BUSY) == 1  # its plain HTTP 200 is cached and replayed
    pauses = [json.loads(line) for line in driver.sidecar.read_bytes().splitlines()]
    assert len(pauses) == 4 and all("HTTP 429" in p["reason"] for p in pauses)


@pytest.mark.parametrize("redirected", [False, True])
def test_a_candidate_pages_own_plain_429_is_its_failed_download(
    tmp_path: Path, offline: pytest.MonkeyPatch, redirected: bool
) -> None:
    # The plain HTTP read made for the render answers 429: the page itself, or a page it
    # redirects to. That is the candidate's own reply, not a provider's quota.
    moved = BUSY + "/moved"

    def reply(url: str, _n: int) -> tuple[int, dict[str, str], bytes]:
        if redirected and url == BUSY:
            return 301, {"location": moved}, b""
        return 429, {"retry-after": "120"}, b"Too Many Requests"

    server = network_server(offline, reply)
    renders = _chromium(offline, set())
    source = _source(tmp_path)
    for _ in range(2):  # never cached: each resume asks again
        with pytest.raises(DownloadFailed, match="HTTP 429") as caught:
            source._snap(BUSY, False)
        assert not isinstance(caught.value, QuotaError)
    assert server.urls.count(moved if redirected else BUSY) == 2
    assert renders == []


def test_a_candidate_pages_rate_limited_403_counts_as_its_own_pause(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    # A 403 with rate-limit headers is the page's own reply. Counting it as a provider
    # quota retried one candidate for the whole seeded draw (2026-12-10).
    network_server(offline, lambda _url, _n: (403, {"x-ratelimit-remaining": "0"}, b""))
    _chromium(offline, set())
    with pytest.raises(DownloadFailed, match="answered HTTP 429") as caught:
        _source(tmp_path)._snap(BUSY, False)
    assert not isinstance(caught.value, QuotaError)


def test_a_block_a_page_whose_first_plain_read_keeps_answering_429_is_rejected(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    # The sampler's first plain read of the page answers 429, before any render. It pauses and
    # counts like the render's 429; it is never sent to a person as a manual observation.
    server = network_server(
        offline, lambda url, n: (429, {}, b"") if url == BUSY else _html(url, n)
    )
    renders = _chromium(offline, set())
    root = tmp_path / "draw"
    source = _source(root, no_manual=False)
    offline.setattr(source, "stream", lambda _family, _rng: iter(map(Candidate, (BUSY, CALM))))
    driver = Driver(tmp_path, source, {"A1": ("docs",)})
    driver.pauses(0, 10, 20)
    tasks = driver.resume(30)
    first = driver.journal[0]
    assert (first["decision"], first["reason"], first["source_url"]) == (
        "rejected",
        KEPT_FAILING,
        BUSY,
    )
    assert [t["url"] for t in tasks] == [CALM]
    assert server.urls.count(BUSY) == 4  # never cached: each resume asks again
    assert BUSY not in renders and not (root / "manual").exists()
    pauses = [json.loads(line) for line in driver.sidecar.read_bytes().splitlines()]
    assert [p["reason"] for p in pauses] == [
        "page answered HTTP 429; pause and retry with the same seed"
    ] * 4


def test_a_c2_missing_page_whose_plain_read_answers_429_is_a_failed_download(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    # The original page renders; the invented missing address beside it answers 429.
    network_server(offline, lambda url, n: _html(url, n) if url == BUSY else (429, {}, b""))
    renders = _chromium(offline, set())
    source = _source(tmp_path)
    with pytest.raises(DownloadFailed, match="HTTP 429") as caught:
        source.capture("C2", 1, Candidate(BUSY), random.Random(1))
    assert not isinstance(caught.value, QuotaError)
    assert renders == [BUSY]


@pytest.mark.parametrize(
    ("reply", "outcome", "message"),
    [
        ((503, {}, b""), Reject, "manual observation unavailable: HTTP 503"),
        ((403, {"retry-after": "60"}, b""), DownloadFailed, "answered HTTP 429"),
    ],
    ids=["5xx-goes-to-a-person", "rate-limited-403-is-the-pages-pause"],
)
def test_a_block_a_first_plain_read_keeps_its_other_failures(
    tmp_path: Path,
    offline: pytest.MonkeyPatch,
    reply: tuple[int, dict[str, str], bytes],
    outcome: type[Exception],
    message: str,
) -> None:
    network_server(offline, lambda _url, _n: reply)
    _chromium(offline, set())
    with pytest.raises(outcome, match=message) as caught:
        _source(tmp_path).capture("A1", 1, Candidate(BUSY), random.Random(1))
    if outcome is not DownloadFailed:
        assert not isinstance(caught.value, DownloadFailed)


def test_a_package_record_429_is_a_quota_and_its_landing_page_429_is_a_download(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    candidate = Candidate(RECORD, "docs")
    network_server(offline, lambda _url, _n: (429, {}, b""))
    _chromium(offline, set())
    source = _source(tmp_path)
    with pytest.raises(QuotaError) as quota:
        source.capture("A1", 1, candidate, random.Random(1))
    assert not isinstance(quota.value, DownloadFailed)
    record = {"info": {"project_urls": {"Documentation": LANDING}}}

    def landing_busy(url: str, _n: int) -> tuple[int, dict[str, str], bytes]:
        if url == RECORD:
            return 200, {"content-type": "application/json"}, json.dumps(record).encode()
        return 429, {}, b""

    network_server(offline, landing_busy)
    with pytest.raises(DownloadFailed, match="HTTP 429"):
        source.capture("A1", 1, candidate, random.Random(1))


@pytest.mark.parametrize(
    "ask",
    [
        lambda index, _net: index.hn(90),
        lambda index, _net: index.github(),
        lambda index, _net: index.tranco_list(),
        lambda index, _net: index._arxiv_window("202612060000", "202612070000"),
        lambda index, _net: next(index.datasets("csv", random.Random(1))),
        lambda _index, net: checked_file(net, RECORD, False),
    ],
    ids=["hn", "github", "tranco", "arxiv", "ckan", "pypi-record"],
)
def test_a_provider_or_index_429_still_pauses_as_a_quota(
    tmp_path: Path, offline: pytest.MonkeyPatch, ask: Callable[[Index, Network], object]
) -> None:
    network_server(offline, lambda _url, _n: (429, {}, b""))
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(QuotaError) as caught:
        ask(Index(net, datetime(2026, 12, 7, 10, 25, tzinfo=UTC)), net)
    assert not isinstance(caught.value, DownloadFailed)


@pytest.mark.parametrize("code", [7, 28])
def test_a_host_that_takes_no_connection_while_the_internet_answers_is_rejected(
    tmp_path: Path, offline: pytest.MonkeyPatch, code: int
) -> None:
    offline.setattr(network.subprocess, "run", _curl_exit(code))
    offline.setattr(network, "reachable", lambda ip, _port: ip == network.ONLINE_PROBE[0])
    with pytest.raises(Reject, match="host unreachable"):
        data_file(Network(tmp_path, Rules((), frozenset())), FLAKY, False)


@pytest.mark.parametrize("code", [28, 56])  # timeout, failed receive
def test_benchmark_3_rejects_a_failed_transfer_while_the_internet_answers(
    tmp_path: Path, offline: pytest.MonkeyPatch, code: int
) -> None:
    offline.setattr(network.subprocess, "run", _curl_exit(code))
    offline.setattr(network, "reachable", lambda _ip, _port: True)
    net = Network(tmp_path, Rules((), frozenset()))
    net.online_failure_rejects = True
    with pytest.raises(Reject, match=f"transfer failed while online \\(curl exit {code}\\)"):
        data_file(net, FLAKY, False)


def test_benchmark_3_still_pauses_when_the_internet_is_down(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    offline.setattr(network.subprocess, "run", _curl_exit(28))
    offline.setattr(network, "reachable", lambda _ip, _port: False)
    net = Network(tmp_path, Rules((), frozenset()))
    net.online_failure_rejects = True
    with pytest.raises(DownloadFailed, match="pause and retry"):
        data_file(net, FLAKY, False)


def test_no_connection_anywhere_is_still_a_pause(
    tmp_path: Path, offline: pytest.MonkeyPatch
) -> None:
    offline.setattr(network.subprocess, "run", _curl_exit(7))
    offline.setattr(network, "reachable", lambda _ip, _port: False)
    with pytest.raises(DownloadFailed, match="pause and retry"):
        data_file(Network(tmp_path, Rules((), frozenset())), FLAKY, False)


def test_the_b3_rule_rejects_after_two_pauses_three_minutes_apart(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 12, 19, 37, tzinfo=UTC)]
    pauses = DownloadPauses(
        tmp_path / "draw-pauses.jsonl", lambda: now[0], least=B3_PAUSES, span=B3_SPAN
    )
    event = {
        "row": "R1",
        "ordinal": 1,
        "attempt": 56,
        "pool": "js",
        "source_url": "https://a.test/",
    }
    assert not pauses.exhausted(event, "page answered HTTP 429")
    now[0] += timedelta(minutes=2)
    assert not pauses.exhausted(event, "page answered HTTP 429")
    now[0] += timedelta(minutes=1)
    assert pauses.exhausted(event, "page answered HTTP 429")
    assert pauses.reason == "download kept failing for 3 minutes"
    assert DownloadPauses(tmp_path / "other.jsonl").reason == KEPT_FAILING


def test_a_dns_outage_pauses_the_draw_instead_of_rejecting_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_dns(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise OSError("nodename nor servname provided")

    monkeypatch.setattr(network.socket, "getaddrinfo", no_dns)
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(PoolError, match="DNS unavailable"):
        net.get("https://gone.example/page", cache=False)


def test_a_name_that_alone_fails_to_resolve_is_still_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def only_probe(host: str, *_args: Any, **_kwargs: Any) -> list[Any]:
        if host == network.DNS_PROBE:
            return [(0, 0, 0, "", ("1.1.1.1", 443))]
        raise OSError("nodename nor servname provided")

    monkeypatch.setattr(network.socket, "getaddrinfo", only_probe)
    net = Network(tmp_path, Rules((), frozenset()))
    with pytest.raises(Reject, match="unresolved address"):
        net.get("https://gone.example/page", cache=False)
