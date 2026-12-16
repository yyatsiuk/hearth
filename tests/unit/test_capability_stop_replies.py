"""A reply that stops the draw is never cached, so the resumed draw asks for it again.

The driver pauses on a stop and resumes with the same seed, and every cached reply is replayed.
A PyPI or GitHub reply refused with HTTP 403 was cached before `checked_file` raised, so "retry
with the same seed" could never succeed: each resume replayed the refusal (second review,
2026-12-07). Every call site that stops the draw on a reply now holds the reply out of the cache.
"""

import json
import random
import subprocess
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from evals.capability import network
from evals.capability.network import Network, PoolError, Reject, Rules
from evals.capability.pools import LiveSource, checked_file
from evals.capability.pools_index import Candidate, Index

type Reply = tuple[int, dict[str, str], bytes]
type Handler = Callable[[str, int], Reply]


class Server:
    """Answers curl through a handler given the URL and how often it has been asked for."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.urls: list[str] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        url = argv[-1]
        self.urls.append(url)
        status, headers, body = self.handler(url, self.urls.count(url))
        Path(argv[argv.index("-o") + 1]).write_bytes(body)
        head = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        Path(argv[argv.index("-D") + 1]).write_text(f"HTTP/2 {status}\r\n{head}", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout=str(status), stderr="")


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


def _json(value: Any, status: int = 200, total: str | None = None) -> Reply:
    headers = {"content-type": "application/json"}
    if total is not None:
        headers["x-total-count"] = total
    return status, headers, json.dumps(value).encode()


def _statuses(root: Path) -> list[int]:
    """The status of every cached reply."""
    return sorted(json.loads(m.read_text(encoding="utf-8"))[0] for m in root.glob("http/*.json"))


def _net(root: Path) -> Network:
    return Network(root, Rules((), frozenset()))


# A refusal with no rate-limit evidence rejects the candidate as not public
# (test_capability_record_classification.py); these replies pause the draw instead.
@pytest.mark.parametrize(
    "refusal",
    [
        _json({"info": {}}, 202),
        (401, {"retry-after": "30"}, b"Unauthorized"),
        (403, {}, b'{"message": "You have exceeded a secondary rate limit."}'),
    ],
)
def test_a_refused_package_or_release_reply_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server], refusal: Reply
) -> None:
    url = "https://registry.example/pypi/tiles/json"
    server = serve(lambda _url, n: refusal if n == 1 else _json({"info": {}}))
    net = _net(tmp_path)
    with pytest.raises(PoolError, match=f"HTTP {refusal[0]}"):
        checked_file(net, url, False)
    assert _statuses(tmp_path) == []
    assert json.loads(checked_file(net, url, False)) == {"info": {}}
    assert json.loads(checked_file(net, url, False)) == {"info": {}}
    assert server.urls == [url, url]
    assert _statuses(tmp_path) == [200]


def test_a_gone_package_is_still_cached_and_rejected_on_replay(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    url = "https://registry.example/pypi/retired/json"
    server = serve(lambda _url, _n: (404, {}, b"Not Found"))
    for _ in range(2):
        with pytest.raises(Reject, match="gone"):
            checked_file(_net(tmp_path), url, False)
    assert server.urls == [url]


SPEC = "https://specs.example/specifications/tiles"
LATEST = SPEC + "/versions/latest"
RECORD_PAGE = "https://records.example/publications/tiles"
PDF = "https://nvlpubs.nist.gov/nistpubs/tiles.pdf"


@pytest.mark.parametrize("status", [404, 410])
def test_a_withdrawn_specification_is_rejected_as_gone(
    tmp_path: Path, serve: Callable[[Handler], Server], status: int
) -> None:
    # A specification with no latest version is a property of the candidate, not an index
    # failure: it used to stop the draw, and the cached refusal stopped every resume.
    serve(lambda _url, _n: (status, {}, b"Not Found"))
    source = LiveSource(_net(tmp_path), date(2030, 1, 1))
    with pytest.raises(Reject, match="gone"):
        source.capture("B4", 1, Candidate(SPEC, "w3c-spec"), random.Random(1))


def test_a_refused_specification_lookup_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    latest = {"status": "Draft", "uri": "https://specs.example/TR/tiles/"}
    server = serve(lambda _url, n: _json({}, 202) if n == 1 else _json(latest))
    source = LiveSource(_net(tmp_path), date(2030, 1, 1))
    with pytest.raises(PoolError, match="HTTP 202"):
        source.capture("B4", 1, Candidate(SPEC, "w3c-spec"), random.Random(1))
    assert _statuses(tmp_path) == []
    with pytest.raises(Reject, match="not a W3C Recommendation"):
        source.capture("B4", 1, Candidate(SPEC, "w3c-spec"), random.Random(1))
    assert server.urls == [LATEST, LATEST]


def test_a_refused_record_page_pauses_instead_of_rejecting_the_publication(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    # A 403 page has no PDF links, so it used to reject the publication as "no indexed PDF".
    # One that reports a rate limit says nothing about the publication, so the draw pauses.
    record = f'<html><body><a href="{PDF}">Full text</a></body></html>'.encode()
    limited = (403, {}, b"Rate limit exceeded")

    def records(url: str, n: int) -> Reply:
        if url == RECORD_PAGE:
            return limited if n == 1 else (200, {"content-type": "text/html"}, record)
        return 404, {}, b""

    serve(records)
    source = LiveSource(_net(tmp_path), date(2030, 1, 1))
    candidate = Candidate(RECORD_PAGE, "nist-detail")
    with pytest.raises(PoolError, match="HTTP 403"):
        source._resolve(candidate, random.Random(1), {})
    assert _statuses(tmp_path) == []
    assert source._resolve(candidate, random.Random(1), {}) == PDF


def test_a_gone_record_page_rejects_the_publication(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    serve(lambda _url, _n: (410, {}, b"Gone"))
    source = LiveSource(_net(tmp_path), date(2030, 1, 1))
    with pytest.raises(Reject, match="gone"):
        source._resolve(Candidate(RECORD_PAGE, "nist-detail"), random.Random(1), {})


def test_a_refused_index_reply_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    found = {"nbHits": 0, "hits": []}
    server = serve(lambda _url, n: _json({}, 403) if n == 1 else _json(found))
    index = Index(_net(tmp_path), date(2030, 1, 1))
    with pytest.raises(PoolError, match="index returned HTTP 403"):
        index.hn(90)
    assert _statuses(tmp_path) == []
    assert index.hn(90) == []
    assert len(server.urls) == 2
    assert _statuses(tmp_path) == [200]


def test_a_refused_tranco_date_reply_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    published = {"list_id": "LIST6", "available": True, "created_on": "2026-12-06T22:00:02"}

    def tranco(url: str, n: int) -> Reply:
        if url.endswith("/2026-12-07"):
            return _json({"available": False}, 404)
        return _json({}, 403) if n == 1 else _json(published)

    serve(tranco)
    index = Index(_net(tmp_path), datetime(2026, 12, 7, 10, 25, tzinfo=UTC))
    with pytest.raises(PoolError, match="index returned HTTP 403"):
        index.tranco_list()
    # The unpublished day stays cached: it is a fact about the list, not a refusal.
    assert _statuses(tmp_path) == [404]
    assert index.tranco_list() == "LIST6"


def test_an_incomplete_github_search_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    item = {"html_url": "https://code.example/tiles/tiles", "full_name": "tiles/tiles"}

    def search(_url: str, n: int) -> Reply:
        return _json({"incomplete_results": n == 1, "total_count": 1, "items": [item]})

    server = serve(search)
    index = Index(_net(tmp_path), date(2030, 1, 1))
    with pytest.raises(PoolError, match="GitHub returned an incomplete search"):
        index.github()
    assert _statuses(tmp_path) == []
    assert [c.label for c in index.github()] == ["tiles/tiles"]
    assert len(server.urls) == 2


def test_an_empty_arxiv_page_inside_the_window_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    def feed(_url: str, n: int) -> Reply:
        entry = "" if n == 1 else "<entry><id>http://arxiv.org/abs/2612.00001</id></entry>"
        body = f"<feed><totalResults>1</totalResults>{entry}</feed>"
        return 200, {"content-type": "application/atom+xml"}, body.encode()

    server = serve(feed)
    index = Index(_net(tmp_path), date(2026, 12, 7))
    with pytest.raises(PoolError, match="incomplete arXiv index"):
        index._arxiv_window("202612060000", "202612070000")
    assert _statuses(tmp_path) == []
    assert [c.url for c in index._arxiv_window("202612060000", "202612070000")] == [
        "https://arxiv.org/pdf/2612.00001"
    ]
    assert len(server.urls) == 2


RECORD = [{"links": [{"rel": "fulltext", "href": "https://reports.example/servlets/purl/1"}]}]


@pytest.mark.parametrize(
    ("first", "message"),
    [
        (_json(RECORD), "no record count"),
        (_json({"error": "busy"}, total="1"), "unexpected OSTI index reply"),
        (_json([], total="1"), "changed during offset sampling"),
    ],
)
def test_an_osti_reply_that_stops_the_draw_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server], first: Reply, message: str
) -> None:
    server = serve(lambda _url, n: first if n == 1 else _json(RECORD, total="1"))
    index = Index(_net(tmp_path), date(2026, 12, 7))
    with pytest.raises(PoolError, match=message):
        next(index.osti(random.Random(1)))
    assert _statuses(tmp_path) == []
    assert next(index.osti(random.Random(1))).url == "https://reports.example/servlets/purl/1"
    assert len(server.urls) == 2


def test_an_empty_catalogue_record_is_asked_for_again(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    resource = {"format": "CSV", "url": "https://tables.example/items.csv"}

    def ckan(url: str, n: int) -> Reply:
        query = parse_qs(urlsplit(url).query)
        if query["rows"] == ["0"]:
            return _json({"result": {"count": 1, "results": []}})
        found = [] if n == 1 else [{"resources": [resource]}]
        return _json({"result": {"count": 1, "results": found}})

    server = serve(ckan)
    index = Index(_net(tmp_path), date(2026, 12, 7))
    with pytest.raises(PoolError, match="catalogue changed during offset sampling"):
        next(index.datasets("csv", random.Random(1)))
    assert _statuses(tmp_path) == [200]  # the catalogue size, read before the empty page
    assert next(index.datasets("csv", random.Random(1))).url == resource["url"]
    # The count, the page short of its own count and its fresh count (both dropped), then the
    # page and its fresh count again.
    assert len(server.urls) == 5


def test_an_offset_past_a_shrunk_catalogue_is_a_missing_resource(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    records = [{"resources": []}] * 9

    def ckan(url: str, _n: int) -> Reply:
        query = parse_qs(urlsplit(url).query)
        if query["rows"] == ["0"]:
            # The first count saw ten records; one was deleted before the draw reached it.
            return _json({"result": {"count": 9 if "start" in query else 10, "results": []}})
        return _json({"result": {"count": 9, "results": records}})

    serve(ckan)
    drawn = list(Index(_net(tmp_path), date(2026, 12, 7)).datasets("csv", random.Random(1)))
    assert {c.kind for c in drawn} == {"missing-resource"}
    assert sum("start=9" in c.url for c in drawn) == 1
    # Replay reads the kept replies and reaches the same decisions.
    again = list(Index(_net(tmp_path), date(2026, 12, 7)).datasets("csv", random.Random(1)))
    assert [c.url for c in again] == [c.url for c in drawn]


def test_held_replies_are_kept_on_success_or_rejection_and_dropped_on_a_stop(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    serve(lambda url, _n: (200, {}, url.encode()))
    net = _net(tmp_path)
    with pytest.raises(PoolError), net.held():
        net.get("https://a.example/1")
        with net.held():
            net.get("https://a.example/2")
        raise PoolError("stop")
    assert not (tmp_path / "http").exists()
    with pytest.raises(ValueError), net.held():
        net.get("https://a.example/3")
        raise ValueError("a bug stops the draw too")
    assert not (tmp_path / "http").exists()
    with pytest.raises(Reject), net.held():
        net.get("https://a.example/4")
        raise Reject("gone")
    with net.held():
        with pytest.raises(PoolError), net.held():
            net.get("https://a.example/5")
            raise PoolError("stop")
        net.get("https://a.example/6")
    cached = sorted(p.read_bytes() for p in (tmp_path / "http").iterdir() if not p.suffix)
    assert cached == [b"https://a.example/4", b"https://a.example/6"]
