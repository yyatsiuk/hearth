"""The R4 frame reads data.gov.au a page of datasets at a time (PROTOCOL-3, 2026-12-13).

data.gov.au answered one-record requests at deep offsets in 33-70 s and often timed out, so the
R4 part paused again and again. An offset whose one-record reply is already cached replays it,
so journaled draws replay byte for byte; any other offset reads its record from one cached page.
"""

import random
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from evals.capability import network
from evals.capability.network import CatalogueUnusable, DownloadFailed, Page, PoolError
from evals.capability.pools_index import CATALOGUE_PAGE, Index

from tests.unit.test_capability_stop_replies import Handler, Reply, Server, _json, _net, serve

__all__ = ["serve"]

ENDPOINT = "https://data.gov.au/data/api/3/action/package_search"
PARAMS = {"fq": 'res_format:"CSV"', "sort": "id asc"}


def _record(name: str) -> dict[str, Any]:
    return {"id": name, "resources": [{"format": "CSV", "url": f"https://t.example/{name}.csv"}]}


RECORDS = [_record(name) for name in ("a", "b", "c")]


def _ckan(url: str, _n: int) -> Reply:
    query = parse_qs(urlsplit(url).query)
    start, rows = int(query.get("start", ["0"])[0]), int(query.get("rows", ["0"])[0])
    found = RECORDS[start : start + rows] if rows else []
    return _json({"result": {"count": len(RECORDS), "results": found}})


def _rows(server: Server) -> list[str]:
    return [parse_qs(urlsplit(u).query)["rows"][0] for u in server.urls]


def test_one_page_serves_every_offset_it_holds(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    server = serve(_ckan)
    index = Index(_net(tmp_path), date(2026, 12, 13))
    drawn = list(index.datasets("csv", random.Random(1)))
    assert sorted(c.url for c in drawn) == sorted(r["resources"][0]["url"] for r in RECORDS)
    # The count, then one page of CATALOGUE_PAGE records and its fresh count: no one-record
    # request.
    assert _rows(server) == ["0", str(CATALOGUE_PAGE), "0"]
    page = parse_qs(urlsplit(server.urls[1]).query)
    assert page["start"] == ["0"] and page["sort"] == ["id asc"]
    # A fresh draw over the same cache asks for nothing.
    assert [
        c.url for c in Index(_net(tmp_path), date(2026, 12, 13)).datasets("csv", random.Random(1))
    ] == [c.url for c in drawn]
    assert len(server.urls) == 3


def test_a_cached_one_record_reply_is_replayed_instead_of_the_page(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    net = _net(tmp_path)
    # A journaled draw cached offset 1's own reply, which named a file the page no longer has.
    single = ENDPOINT + "?" + urlencode(PARAMS | {"rows": 1, "start": 1})
    earlier = _json({"result": {"count": 3, "results": [_record("journaled")]}})
    path = tmp_path / "http" / network.hashlib.sha256(single.encode()).hexdigest()
    net._write(path, path.with_suffix(".json"), Page(single, *earlier), network.utc_now())
    server = serve(_ckan)
    drawn = list(Index(net, date(2026, 12, 13)).datasets("csv", random.Random(1)))
    urls = {c.url for c in drawn}
    assert "https://t.example/journaled.csv" in urls
    assert "https://t.example/b.csv" not in urls
    assert single not in server.urls
    assert _rows(server) == ["0", str(CATALOGUE_PAGE), "0"]


def test_a_deep_offset_reads_the_page_that_holds_it(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    total = 2 * CATALOGUE_PAGE + 5

    def ckan(url: str, _n: int) -> Reply:
        query = parse_qs(urlsplit(url).query)
        start, rows = int(query.get("start", ["0"])[0]), int(query["rows"][0])
        found = [_record(str(i)) for i in range(start, min(total, start + rows))] if rows else []
        return _json({"result": {"count": total, "results": found}})

    server = serve(ckan)
    rng = random.Random(7)
    order = list(range(total))
    random.Random(7).shuffle(order)
    first = next(Index(_net(tmp_path), date(2026, 12, 13)).datasets("csv", rng))
    assert first.url == f"https://t.example/{order[0]}.csv"
    start = parse_qs(urlsplit(server.urls[1]).query)["start"]
    assert start == [str(order[0] - order[0] % CATALOGUE_PAGE)]


def test_only_a_page_request_waits_longer_than_a_candidate(
    tmp_path: Path, serve: Callable[[Handler], Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], float]] = []
    server = serve(_ckan)

    def run(argv: list[str], **kwargs: Any) -> Any:
        calls.append((argv, kwargs["timeout"]))
        return server(argv, **kwargs)

    monkeypatch.setattr(network.subprocess, "run", run)
    net = _net(tmp_path)
    next(Index(net, date(2026, 12, 13)).datasets("csv", random.Random(1)))
    net.get("https://t.example/a.csv")

    def limits(argv: list[str]) -> tuple[str, str]:
        return argv[argv.index("--max-time") + 1], argv[argv.index("--speed-time") + 1]

    count, page, fresh, candidate = calls
    assert limits(count[0]) == limits(fresh[0]) == limits(candidate[0]) == ("300", "150")
    assert limits(page[0]) == ("900", "600")
    assert (count[1], page[1], fresh[1], candidate[1]) == (310, 910, 310, 310)


def _broken_page(page_count: int, fresh_count: int, *, empty: bool = True) -> Handler:
    """A 5,597-dataset frame whose first page reply reports page_count (and holds no records if
    empty), and whose first fresh count reports fresh_count. Later replies are whole."""

    def ckan(url: str, n: int) -> Reply:
        query = parse_qs(urlsplit(url).query)
        rows, start = query["rows"][0], query.get("start")
        if rows == "0":
            broken = start is not None and n == 1
            return _json({"result": {"count": fresh_count if broken else 5597}})
        found = [_record(str(i)) for i in range(int(start[0]), int(start[0]) + int(rows))]
        if n == 1:
            return _json({"result": {"count": page_count, "results": [] if empty else found}})
        return _json({"result": {"count": 5597, "results": found}})

    return ckan


def test_a_collapsed_count_makes_the_catalogue_unusable_and_caches_nothing(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    # data.gov.au answered a page with a count of 84 and no records (2026-12-13). Even a fresh
    # count that agrees does not make 1,000 offsets missing resources: the frame is unusable, so
    # a full data slot switches to the reserve (test_capability_b3_data_reserve.py).
    server = serve(_broken_page(84, 84))
    offset = next(o for o in _order(5597, 3) if 4000 <= o < 5000)
    index = Index(_net(tmp_path), date(2026, 12, 13))
    # datasets() reads every record inside held(), as here.
    with (
        pytest.raises(CatalogueUnusable, match="catalogue holds 84 of the frame's 5597"),
        index.net.held(),
    ):
        index._dataset(ENDPOINT, PARAMS, offset, 5597)
    assert not (tmp_path / "http").exists()
    assert index._dataset(ENDPOINT, PARAMS, offset, 5597) == _record(str(offset))
    assert _rows(server) == [str(CATALOGUE_PAGE), "0", str(CATALOGUE_PAGE), "0"]


def test_a_page_whose_count_disagrees_with_a_fresh_count_is_not_kept(
    tmp_path: Path, serve: Callable[[Handler], Server]
) -> None:
    # A whole page, but the catalogue moved between the page and its count.
    serve(_broken_page(5590, 5597, empty=False))
    index = Index(_net(tmp_path), date(2026, 12, 13))
    # datasets() reads every record inside held(), as here.
    with (
        pytest.raises(PoolError, match="catalogue changed during offset sampling"),
        index.net.held(),
    ):
        index._dataset(ENDPOINT, PARAMS, 4321, 5597)
    assert not (tmp_path / "http").exists()


def _order(total: int, seed: int) -> list[int]:
    order = list(range(total))
    random.Random(seed).shuffle(order)
    return order


@pytest.mark.parametrize(
    "failure,unusable",
    [
        ((504, {}, b""), True),
        ("online", True),
        ("offline", False),
    ],
)
def test_a_failing_page_is_the_catalogues_only_when_the_internet_answers(
    tmp_path: Path,
    serve: Callable[[Handler], Server],
    monkeypatch: pytest.MonkeyPatch,
    failure: object,
    unusable: bool,
) -> None:
    monkeypatch.setattr("evals.capability.pools_index.sleep", lambda _s: None)
    server = serve(_ckan)
    net = _net(tmp_path)
    net.online_failure_rejects = True
    if isinstance(failure, tuple):
        server.handler = lambda url, n: failure if "rows=1000" in url else _ckan(url, n)
    else:

        def run(argv: list[str], **kwargs: Any) -> Any:
            if "rows=1000" in argv[-1]:
                return network.subprocess.CompletedProcess(argv, 28, stdout="", stderr="")
            return server(argv, **kwargs)

        monkeypatch.setattr(network.subprocess, "run", run)
        monkeypatch.setattr(network, "reachable", lambda *_a: failure == "online")
    index = Index(net, date(2026, 12, 13))
    expected = CatalogueUnusable if unusable else DownloadFailed
    with pytest.raises(expected) as caught, net.held():
        index._dataset(ENDPOINT, PARAMS, 1, 3)
    assert isinstance(caught.value, CatalogueUnusable) == unusable


@pytest.mark.parametrize(
    "failure,unusable",
    [
        ((504, {}, b""), True),
        ((502, {}, b""), True),
    ],
)
def test_a_failing_fresh_count_is_the_catalogues_too(
    tmp_path: Path,
    serve: Callable[[Handler], Server],
    monkeypatch: pytest.MonkeyPatch,
    failure: Reply,
    unusable: bool,
) -> None:
    # On 2026-12-13 the page answered and the fresh count that checks it answered HTTP 504,
    # which paused the R4 part instead of handing the slot to the reserve.
    monkeypatch.setattr("evals.capability.pools_index.sleep", lambda _s: None)
    server = serve(_ckan)
    net = _net(tmp_path)
    net.online_failure_rejects = True
    server.handler = lambda url, n: (
        failure if "rows=0" in url and "start=" in url else _ckan(url, n)
    )
    index = Index(net, date(2026, 12, 13))
    with pytest.raises(CatalogueUnusable, match="catalogue count failed") as caught, net.held():
        index._dataset(ENDPOINT, PARAMS, 1, 3)
    assert isinstance(caught.value, CatalogueUnusable) == unusable
