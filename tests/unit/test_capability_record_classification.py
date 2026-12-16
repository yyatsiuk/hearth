"""Two classification gaps: a record page that is not public, and OSTI full text that is no PDF.

A candidate's own record (PyPI or GitHub release record, W3C latest-version record, NIST record
page) that answered 401, 403 or 451 paused the draw, so the resumed draw asked again forever. A
refusal with no rate-limit evidence is a property of the candidate: it is rejected as not public.
A refusal that reports a rate limit still pauses, and HTTP 202 still pauses.

DRAW.md B2 requires each OSTI.GOV record's full-text PDF. The record JSON declares no media
type, so a full-text link enters the frame only when its URL is a PDF or OSTI's full-text
servlet. Hosts and records here are invented.
"""

import json
import random
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from evals.capability import network
from evals.capability.network import Network, PoolError, QuotaError, Reject, Rules
from evals.capability.pools import LiveSource, checked_file
from evals.capability.pools_index import Candidate, Index

from tests.unit.test_capability_stop_replies import Handler, Reply, Server

RECORD = "https://registry.example/pypi/tiles/json"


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


def _net(root: Path) -> Network:
    return Network(root, Rules((), frozenset()))


def _cached(root: Path) -> list[int]:
    return sorted(json.loads(m.read_text(encoding="utf-8"))[0] for m in root.glob("http/*.json"))


@pytest.mark.parametrize("status", [401, 403, 451])
def test_a_record_refused_without_a_rate_limit_is_not_public(
    tmp_path: Path, serve: Callable[[Handler], Server], status: int
) -> None:
    server = serve(lambda _url, _n: (status, {"content-type": "text/html"}, b"Access denied"))
    for _ in range(2):
        with pytest.raises(Reject, match="not public"):
            checked_file(_net(tmp_path), RECORD, False)
    # A rejection is the candidate's own property, so the resumed draw may replay it.
    assert server.urls == [RECORD] and _cached(tmp_path) == [status]


RATE_LIMITED: list[Reply] = [
    (401, {"retry-after": "60"}, b"Unauthorized"),
    (451, {"x-ratelimit-remaining": "0"}, b"Unavailable"),
    (403, {}, b'{"message": "You have exceeded a secondary rate limit."}'),
    (403, {}, b"API Rate Limit exceeded for this address"),
    (403, {"retry-after": "60"}, b"Forbidden"),
]


@pytest.mark.parametrize("refusal", RATE_LIMITED)
def test_a_record_refused_with_a_rate_limit_pauses_and_is_asked_again(
    tmp_path: Path, serve: Callable[[Handler], Server], refusal: Reply
) -> None:
    ok: Reply = (200, {"content-type": "application/json"}, b'{"info": {}}')
    server = serve(lambda _url, n: refusal if n == 1 else ok)
    # A rate limit says nothing about the candidate: the draw pauses and asks again later.
    with pytest.raises(QuotaError):
        checked_file(_net(tmp_path), RECORD, False)
    assert _cached(tmp_path) == []
    assert json.loads(checked_file(_net(tmp_path), RECORD, False)) == {"info": {}}
    assert len(server.urls) == 2


def test_an_accepted_but_unfinished_record_still_pauses(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    serve(lambda _url, n: (202, {}, b"") if n == 1 else (200, {}, b"{}"))
    with pytest.raises(PoolError, match="HTTP 202") as caught:
        checked_file(_net(tmp_path), RECORD, False)
    assert not isinstance(caught.value, QuotaError)
    assert _cached(tmp_path) == []


SPEC = "https://specs.example/specifications/tiles"
NIST_RECORD = "https://records.example/publications/tiles"


def _a1(source: LiveSource) -> None:
    source.capture("A1", 1, Candidate(RECORD, "docs", "tiles"), random.Random(1))


def _b4(source: LiveSource) -> None:
    source.capture("B4", 1, Candidate(SPEC, "w3c-spec"), random.Random(1))


def _b2(source: LiveSource) -> None:
    source.capture("B2", 1, Candidate(NIST_RECORD, "nist-detail"), random.Random(1))


def _b6_pypi(source: LiveSource) -> None:
    source.capture("B6", 1, Candidate(RECORD, "pypi", "tiles"), random.Random(1))


def _b6_github(source: LiveSource) -> None:
    repo = Candidate("https://code.example/tiles/tiles", "github", "tiles/tiles")
    source.capture("B6", 1, repo, random.Random(1))


@pytest.mark.parametrize("draw", [_a1, _b4, _b2, _b6_pypi, _b6_github])
def test_every_record_page_rejects_a_candidate_that_is_not_public(
    tmp_path: Path, serve: Callable[[Handler], Server], draw: Callable[[LiveSource], None]
) -> None:
    serve(lambda _url, _n: (403, {"content-type": "text/html"}, b"Forbidden"))
    with pytest.raises(Reject, match="not public"):
        draw(LiveSource(_net(tmp_path), date(2030, 1, 1)))


def _osti(*links: dict[str, Any]) -> Handler:
    def answer(_url: str, _n: int) -> Reply:
        records = [{"osti_id": "7", "links": [{"rel": "citation", "href": "x"}, *links]}]
        headers = {"content-type": "application/json", "x-total-count": "1"}
        return 200, headers, json.dumps(records).encode()

    return answer


def _fulltext(href: str, **extra: str) -> dict[str, Any]:
    return {"rel": "fulltext", "href": href} | extra


@pytest.mark.parametrize(
    "link",
    [
        _fulltext("https://reports.example/servlets/purl/7"),
        _fulltext("https://reports.example/files/7/report.PDF"),
        _fulltext("https://publisher.example/get?id=7", type="application/pdf"),
    ],
)
def test_an_osti_full_text_pdf_enters_the_frame(
    tmp_path: Path, serve: Callable[[Handler], Server], link: dict[str, Any]
) -> None:
    serve(_osti(link))
    candidate = next(Index(_net(tmp_path), date(2026, 12, 7)).osti(random.Random(1)))
    assert candidate == Candidate(link["href"], "pdf")


@pytest.mark.parametrize(
    "link",
    [
        _fulltext("https://publisher.example/article/7"),
        _fulltext("https://reports.example/servlets/purl/7/landing.html"),
        _fulltext("https://reports.example/files/7/report.pdf", type="text/html"),
    ],
)
def test_osti_full_text_that_is_not_a_pdf_stays_out_of_the_frame(
    tmp_path: Path, serve: Callable[[Handler], Server], link: dict[str, Any]
) -> None:
    serve(_osti(link))
    candidate = next(Index(_net(tmp_path), date(2026, 12, 7)).osti(random.Random(1)))
    assert candidate.kind == "missing-resource"


def test_only_the_pdf_among_several_full_text_links_can_be_drawn(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    pdf = "https://reports.example/servlets/purl/7"
    links = [_fulltext("https://publisher.example/article/7"), _fulltext(pdf)]
    serve(_osti(*links))
    index = Index(_net(tmp_path), date(2026, 12, 7))
    for seed in range(8):
        assert next(index.osti(random.Random(seed))).url == pdf
