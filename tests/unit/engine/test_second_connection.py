"""A second connection for a file that arrives slowly (docs/DESIGN.md section 5, "A slow file")."""

import asyncio
import re
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import cast

import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.direct.arrival import arrival, cut_in_time
from hearth.engine.direct.second_connection import SecondConnection
from hearth.engine.direct.unfinished import Cut
from hearth.engine.pdf.reader import _parse_pdf
from hearth.models import Document, ScrapeOptions
from hearth.raw_resource import RawResource
from hearth.reading.request_budget import RequestBudget
from hearth.reading.timing import Gathered
from tests.support.slow_file import SlowFile, padded_pdf, slow_file

PAGES = 60  # 3 MB: 7.5 seconds at the server's speed on one connection.
LONG = ScrapeOptions(timeout_s=30)


@pytest.fixture(autouse=True)
def parser_in_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Starting the parser's own process can take seconds on a busy machine."""
    one_at_a_time = threading.Lock()  # Two at once can break a library that loads on first use.

    def read(
        raw: RawResource, *, deadline: float, first_page: int, searching: bool, **_: object
    ) -> Document:
        with one_at_a_time:
            return _parse_pdf(raw, first_page, 30, searching=searching)

    monkeypatch.setattr("hearth.engine.direct.resources.read_pdf", read)


@pytest.fixture(scope="module")
def body() -> bytes:
    return padded_pdf(PAGES)


@pytest.fixture
def site(body: bytes) -> Iterator[SlowFile]:
    with slow_file(body) as file:
        yield file


@asynccontextmanager
async def reading(**policy: object) -> AsyncIterator[Engine]:
    defaults = {
        "allow_private_hosts": True,
        "default_min_interval_s": 0,
        "default_jitter_s": 0,
        **policy,
    }
    async with Engine(Settings(policy_defaults=defaults, http_first={"enabled": False})) as engine:
        yield engine


def whole(document: Document) -> bool:
    """Every page, in order, each with its own line: the parts were joined where they meet."""
    lines = re.findall(r"^Sheet (\d+) lists the harbour lamps in order\.$", document.markdown, re.M)
    return document.ok and [int(n) for n in lines] == list(range(1, PAGES + 1))


@pytest.mark.parametrize("tag", ['"one"', ""])
async def test_a_slow_file_comes_over_two_connections(
    site: SlowFile, body: bytes, tag: str
) -> None:
    site.tag = tag  # Without one the parts are known by their size and the bytes both have.
    async with reading() as engine:
        document = await engine.scrape(site.url(), LONG)
    assert whole(document) and "pdf_unfinished" not in document.diagnostics.warnings
    assert site.asked[0] is None
    parts = [re.fullmatch(r"bytes=(\d+)-(\d+)", asked or "") for asked in site.asked[1:]]
    spans = [(int(part[1]), int(part[2]) + 1) for part in parts if part]
    # With a validator the file's end comes first, then half of what is still to come before it.
    assert len(spans) == len(parts) == (2 if tag else 1) and spans[0][1] == len(body)
    assert spans[-1][0] > len(body) // 2 and (not tag or spans[1][1] == spans[0][0])
    assert site.sent[None] < 0.9 * len(body)  # The first stopped where the part begins.


async def test_a_file_too_slow_for_one_connection_is_read_whole(
    site: SlowFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hearth.engine.direct.unfinished._END_BYTES", 16_000)
    site.speed = 200_000  # 15 seconds alone.
    async with reading() as engine:
        document = await engine.scrape(site.url(), ScrapeOptions(timeout_s=14))
    assert whole(document) and len(site.asked) == 3


@pytest.mark.parametrize(
    "answer", ["refused", "another version", "other bytes", "another size", "no ranges", "crawls"]
)
async def test_a_part_of_no_use_leaves_the_first_download_alone(
    site: SlowFile, answer: str
) -> None:
    site.part_status = 403 if answer == "refused" else 206
    site.part_tag = '"two"' if answer == "another version" else None
    if answer in {"other bytes", "another size"}:
        site.tag, other = "", padded_pdf(PAGES, "station")
        site.part_body = other if answer == "other bytes" else other + b"\n"
    site.part_speed = 4_000 if answer == "crawls" else None
    site.ranges = answer != "no ranges"
    async with reading() as engine:
        started = time.monotonic()
        document = await engine.scrape(site.url(), LONG)
        took = time.monotonic() - started
    assert whole(document) and len(site.asked) == 2
    assert took < 25  # 7.5 seconds alone; the crawling part would need minutes.


async def test_a_site_allowed_one_request_at_a_time_gets_one(site: SlowFile) -> None:
    async with reading(default_max_concurrency=1) as engine:
        assert whole(await engine.scrape(site.url(), LONG))
    assert site.asked == [None]


async def test_another_read_of_the_site_takes_the_place(site: SlowFile) -> None:
    async with reading() as engine:
        slow = asyncio.create_task(engine.scrape(site.url(), LONG))
        while len(site.asked) < 2:  # noqa: ASYNC110 - the server counts in its own thread
            await asyncio.sleep(0.05)
        site.speed = 50_000_000  # For the requests from here on.
        started = time.monotonic()
        other = await engine.scrape(site.url("/other.pdf"), LONG)
        assert whole(other) and time.monotonic() - started < 2 and not slow.done()
        assert whole(await slow)


# What the server does to a file too long for one connection; first 200 KB/s for each.
LATE: dict[str, dict[str, object]] = {
    "shares its speed": {"shared": True},
    "is slow": {"speed": 120_000},
    "slows down": {"then": (5.0, 60_000, False)},
    "slows down when two were nearly done": {"then": (7.0, 60_000, False)},
    "shares its speed later": {"then": (5.0, 200_000, True)},
}


@pytest.mark.parametrize("server", LATE)
async def test_a_file_too_long_for_the_call_gives_no_fewer_pages(
    body: bytes, monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    monkeypatch.setattr("hearth.engine.direct.unfinished._END_BYTES", 150_000)

    async def pages(engine: Engine) -> int:
        with slow_file(body) as site:
            site.speed = 200_000
            for name, value in LATE[server].items():
                setattr(site, name, value)
            document = await engine.scrape(site.url(), ScrapeOptions(timeout_s=14))
        return len(re.findall(r"^Sheet \d+ lists", document.markdown, re.M))

    # A site allowed one request at a time gets no second connection. Both under the same load.
    async with reading(default_max_concurrency=1) as one, reading() as two:
        alone, helped = await asyncio.gather(pages(one), pages(two))
    assert alone > 5 and helped >= alone - 1


def test_the_parts_meet_where_the_second_begins() -> None:
    first, second = Gathered(), Gathered()
    for piece in (b"abcd", b"efgh", b"ijkl"):
        first.extend(piece)
    for piece in (b"GH", b"IJKLMN"):
        second.extend(piece)
    assert first.part(3, 9) == b"defghi" and second.part(0, 2) == b"GH"
    first.join(6, second)
    assert bytes(first) == b"abcdefGHIJKLMN" and len(first) == 14


class _LastPart:
    """A second connection that has brought the last bytes when the first is stopped."""

    settled = None

    def look(self, got: int, speed: float) -> int:
        return 10**9  # Late, whatever comes.

    def end_s(self, speed: float) -> float:
        return 0.0

    def completes(self, body: Gathered) -> bool:
        return False

    async def end(self) -> bytes:
        return b"end"

    async def close(self) -> None:
        pass


@pytest.mark.parametrize("status", [200, 206])
async def test_a_stopped_part_is_never_taken_for_a_whole_one(status: int) -> None:
    """Whoever joins a 206 to what is held counts its bytes: zeros for a gap would be the file."""
    headers = {"content-length": "1000", "etag": '"one"'}
    if status == 206:
        headers["content-range"] = "bytes 0-999/1000"
    watched = arrival(status, headers, RequestBudget(0.3, exclude_queue=False), latest_s=0.1)
    body = Gathered()
    with pytest.raises(Cut) as stopped:
        async with cut_in_time(watched, body, cast(SecondConnection, _LastPart())) as came:
            body.extend(b"begun")
            came()
            await asyncio.sleep(5)
    if status == 200:
        assert stopped.value.missing == (5, 997) and stopped.value.body[997:] == b"end"
    else:
        assert stopped.value.body == b"begun"
