"""NIST's publication search shows only a Next link, so its size comes from the results line.

Walking every page to find the last one took about 3,000 requests at 2 s each, and NIST reset
the connection after about 170 of them (2026-12-07), so a draw could never finish the walk.
"""

import random
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from evals.capability.network import Network, Page, Rules
from evals.capability.pools import LiveSource
from evals.capability.pools_index import NIST_SPECIAL_PUBLICATIONS, Index
from evals.capability.sample import draw
from evals.capability.tasks import Record

BASE = "https://www.nist.gov/publications/search"


def _page(number: int, total: int, size: int, *, shown: bool) -> bytes:
    first = number * size
    rows = range(first, min(first + size, total))
    links = "".join(f'<a href="/publications/report-{i}">Report {i}</a>' for i in rows)
    pager = f'<a href="/publications/search?page={number + 1}">Next</a>' if rows else ""
    line = f"<p>Displaying {first + 1} - {first + len(rows)} of {total}</p>" if shown else ""
    return f"<html><body>{line}{links}{pager}</body></html>".encode()


class FakeNist(Index):
    """Serves a next-only listing and records which page numbers were requested."""

    def __init__(self, root: Path, total: int, size: int, *, shown: bool = True) -> None:
        super().__init__(Network(root, Rules.read(frozenset())), date(2026, 12, 7))
        self.total, self.size, self.shown = total, size, shown
        self.requested: list[int] = []

    def source(self, url: str) -> Page:
        parts = urlsplit(url)
        assert parts.scheme + "://" + parts.netloc + parts.path == BASE
        number = int(parse_qs(parts.query).get("page", ["0"])[0])
        self.requested.append(number)
        body = _page(number, self.total, self.size, shown=self.shown)
        return Page(url, 200, {}, body)


def test_the_results_line_sizes_the_frame_without_walking(tmp_path: Path) -> None:
    index = FakeNist(tmp_path, total=74_754, size=25)
    stream = index.government("nist", random.Random(5))
    first = next(stream)
    assert first.kind == "nist-detail"
    assert len(index.requested) <= 2
    drawn = [n for n in index.requested if n]
    assert all(0 < n <= 2_990 for n in drawn)


def test_every_page_of_the_displayed_frame_can_be_drawn(tmp_path: Path) -> None:
    index = FakeNist(tmp_path, total=101, size=25)
    found = {c.url for c in index.government("nist", random.Random(2))}
    assert len(found) == 101
    assert sorted(set(index.requested)) == [0, 1, 2, 3, 4]


def test_a_listing_without_a_results_line_is_still_walked(tmp_path: Path) -> None:
    index = FakeNist(tmp_path, total=60, size=25, shown=False)
    found = {c.url for c in index.government("nist", random.Random(2))}
    assert len(found) == 60
    assert index.requested[:4] == [0, 1, 2, 3]


class SeriesNist(FakeNist):
    """Also records the series filter each request carried."""

    def __init__(self, root: Path, total: int, size: int) -> None:
        super().__init__(root, total, size)
        self.series: list[list[str]] = []

    def source(self, url: str) -> Page:
        self.series.append(parse_qs(urlsplit(url).query).get("ps", []))
        return super().source(url)


def test_the_special_publication_frame_filters_every_request_to_that_series(
    tmp_path: Path,
) -> None:
    # Pilot 2026-12-10: 20% of Special Publications had 100+ pages against about 3% of the
    # whole publication search, which is mostly journal articles.
    index = SeriesNist(tmp_path, total=101, size=25)
    found = list(index.stream("nist-sp", random.Random(2)))
    assert len({c.url for c in found}) == 101
    assert {c.kind for c in found} == {"nist-detail"}
    assert index.series and all(ps == [NIST_SPECIAL_PUBLICATIONS] for ps in index.series)


def test_the_benchmark_two_frame_keeps_the_whole_search(tmp_path: Path) -> None:
    index = SeriesNist(tmp_path, total=101, size=25)
    list(index.stream("nist", random.Random(2)))
    assert index.series and all(ps == [] for ps in index.series)


def test_t1_uses_the_publication_index_even_when_the_pdf_has_no_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = LiveSource(Network(tmp_path, Rules((), frozenset())), date(2026, 12, 13))
    detail = "https://www.nist.gov/publications/fixture"
    pdf = "https://nvlpubs.nist.gov/fixture.pdf"

    def get(url: str, **kwargs: object) -> Page:
        if url == BASE + "?ps=8681":
            body = (
                '<article><header><h3><a href="/publications/fixture">Survey 1990</a></h3>'
                '<div class="nist-teaser__date">June 10, 2018</div></header></article>'
                '<a href="/publications/fixture">Duplicate link</a>'
            )
        else:
            assert url == detail
            body = f'<a href="{pdf}">PDF</a>'
        return Page(url, 200, {}, body.encode())

    monkeypatch.setattr(source.net, "get", get)
    monkeypatch.setattr(source, "_pdf", lambda *args: {})

    def write(row: str, n: int, url: str, evidence: Record, rng: random.Random) -> Record:
        assert evidence["document_title"] == "Survey 1990"
        assert evidence["publisher"] == "National Institute of Standards and Technology"
        assert evidence["year"] == "2018"
        return {"id": "T1-01", "row": row, "url": url}

    events: list[Record] = []
    plan = {"T1": ("nist-sp",)}
    assert len(list(source.index.stream("nist-sp", random.Random(1)))) == 1
    assert draw("seed", plan, source, write, events.append)[0]["url"] == pdf
    assert len(events) == 1 and events[0]["decision"] == "kept"


class DatedNist(FakeNist):
    """A Special Publication listing whose rows carry a date and link each record twice."""

    def source(self, url: str) -> Page:
        number = int(parse_qs(urlsplit(url).query).get("page", ["0"])[0])
        first = number * self.size
        rows = range(first, min(first + self.size, self.total))
        body = "".join(
            f'<article><h3><a href="/publications/report-{i}">Report {i}</a></h3>'
            f'<div class="nist-teaser__date">May 2, {2000 + i % 20}</div>'
            f'<a href="/publications/report-{i}">Read more</a></article>'
            for i in rows
        )
        line = f"<p>Displaying {first + 1} - {first + len(rows)} of {self.total}</p>"
        pager = f'<a href="/publications/search?page={number + 1}">Next</a>'
        return Page(url, 200, {}, f"<html><body>{line}{body}{pager}</body></html>".encode())


def test_naming_the_records_keeps_the_journaled_order(tmp_path: Path) -> None:
    # A draw journal replays the NIST order. Names must not reorder or duplicate records.
    named = list(DatedNist(tmp_path, total=60, size=25).stream("nist-sp", random.Random(4)))
    old = [f"https://www.nist.gov/publications/report-{i}" for i in range(60)]
    rng = random.Random(4)
    pages = [0, 1, 2]
    rng.shuffle(pages)
    expected: list[str] = []
    for number in pages:
        rows = sorted(old[number * 25 : number * 25 + 25])
        rng.shuffle(rows)
        expected += rows
    assert [c.url for c in named] == expected
    assert named[0].title.startswith("Report ") and named[0].year.startswith("20")
