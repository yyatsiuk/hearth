"""The pages the bench reads. They stay outside the repository; nothing here prints their text.

Sets: stored (11 large pages), ordinary (300 from the public WCXB development set), eval (Chrome
captures of the eval cases), served (their plain responses), made-up (written by made_up.py),
tests (corners.py and record_tests.py write them). 100 pages are held back: 70 ordinary, 30
Chrome. Only join_check.py opens them.
"""

from __future__ import annotations

import datetime
import gzip
import os
import pickle
import random
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path
from typing import Any

import chrome_route
import corners
import made_up

from hearth.engine.document import assemble
from hearth.engine.http_first import extract
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import ScrapeOptions
from hearth.raw_resource import RawResource

HOME = Path(os.environ.get("HEARTH_RUST_BENCH", Path.home() / ".hearth/rust-bench"))
PROGRAM = Path.home() / ".hearth/research/program-2026-12-21"
WCXB = Path.home() / ".hearth/research/independent-2026-12-16/downloads/wcxb/dev/html"
EVALS = Path.home() / ".hearth/evals"
READ_AT = datetime.datetime(2026, 12, 21, tzinfo=datetime.UTC)
SETS = ("stored", "ordinary", "eval", "served", "made-up", "tests")
OPEN = ("made-up", "tests")  # nobody's text: a difference may be shown in full
WHOLE = False  # join_check.py sets it
Page = tuple[str, Callable[[], Any]]  # a name, and the read to do


def options(number: int) -> Any:
    """Every fourth page with its images, every fourth in full mode."""
    return ScrapeOptions(include_images=number % 4 == 1, mode="full" if number % 4 == 3 else "main")


def _plain(
    url: str, body: bytes, headers: dict[str, str], number: int = 0, status: int = 200
) -> Callable[[], Any]:
    raw = RawResource(
        url=url, final_url=url, status=status, headers=headers, body=body, fetched_at=READ_AT
    )
    return lambda: extract.read_plain(raw, options(number))


def _wcxb() -> list[Path]:
    found = sorted(p for p in WCXB.iterdir() if p.name.endswith((".html", ".html.gz")))
    random.Random(1222).shuffle(found)  # noqa: S311 - the slice's own order
    return found


def _captures() -> list[Path]:
    found = sorted((EVALS / "snapshots").glob("*.json.zst"))
    random.Random(1222).shuffle(found)  # noqa: S311 - the slice's own order
    return found


def ordinary(files: list[Path]) -> Iterator[Page]:
    for number, file in enumerate(files):
        body = gzip.decompress(file.read_bytes()) if file.suffix == ".gz" else file.read_bytes()
        name = file.name.split(".")[0]
        yield (
            name,
            _plain(
                f"https://site.example/{name}",
                body,
                {"content-type": "text/html; charset=utf-8"},
                number,
            ),
        )


def chrome(files: list[Path]) -> Iterator[Page]:
    for number, file in enumerate(files):
        yield file.name.removesuffix(".json.zst"), _drawn(PageSnapshot.load(file), number)


def _drawn(snapshot: Any, number: int) -> Callable[[], Any]:
    """While pages are recorded: the steps of a capture, then the read. For the join: the read
    alone, from a capture that keeps its steps."""

    def read() -> Any:
        chrome_route.run(snapshot, number)
        return assemble.from_snapshot(snapshot, options(number))

    def whole() -> Any:
        made = (
            held.setdefault("page", None)
            or held.update(page=chrome_route.captured(snapshot, number))
            or held["page"]
        )
        return assemble.from_snapshot(made, options(number))

    held: dict[str, Any] = {}
    return whole if WHOLE else read


def stored() -> Iterator[Page]:
    for file in sorted((PROGRAM / "perf/raw").glob("*.pkl")):
        url, final, status, headers, body = pickle.loads(file.read_bytes())  # noqa: S301 - our own file
        yield file.stem, _plain(final or url, body, headers, 0, status)


def _served(raw: RawResource, asked: ScrapeOptions) -> Any:
    return extract.read_plain(raw, asked)


def served() -> Iterator[Page]:
    kept_back = {file.name.removesuffix(".json.zst") for file in _captures()[:30]}
    for number, file in enumerate(sorted((EVALS / "raw").glob("*.json"))):
        raw = RawResource.load(file.with_suffix(""))
        # A held-back capture keeps its plain response back too.
        if "html" in raw.headers.get("content-type", "") and file.stem not in kept_back:
            yield file.stem, partial(_served, raw, options(number))


def _both_ways(found: Iterable[tuple[str, str, bytes, dict[str, str]]]) -> Iterator[Page]:
    """Half as plain responses, half with the boxes and styles Chrome would report."""
    for seed, (name, url, body, headers) in enumerate(found):
        if seed % 2 == 0:
            yield name, _plain(url, body, headers, seed // 2)
        else:
            raw = RawResource(
                url=url, final_url=url, status=200, headers=headers, body=body, fetched_at=READ_AT
            )
            yield name, _drawn(made_up.drawn(extract.layout_free_snapshot(raw), seed), seed // 2)


def _rules() -> Iterator[Page]:
    import rules  # noqa: PLC0415 - it needs this module first

    return rules.pages()


# "corners" and "rules" are recorded into the set `tests`.
READ: dict[str, Callable[[], Iterator[Page]]] = {
    "stored": stored,
    "ordinary": lambda: ordinary(_wcxb()[:300]),
    "eval": lambda: chrome(_captures()[30:]),
    "served": served,
    "made-up": lambda: _both_ways(made_up.pages(400)),
    "corners": lambda: _both_ways(corners.pages()),
    "rules": _rules,
}


def pages(which: str) -> Iterator[Page]:
    if which not in READ:
        raise SystemExit(f"no set {which}; one of {', '.join(SETS)}")
    return READ[which]()


def held_back() -> Iterator[Page]:
    """For join_check.py alone. A builder who opens these takes away the only honest test of the
    join."""
    yield from ordinary(_wcxb()[300:370])
    yield from chrome(_captures()[:30])
