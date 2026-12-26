"""A PDF too slow for the call: the pages that are here, then only the missing bytes.

docs/DESIGN.md section 5, "A file that did not arrive".
"""

import re
from collections.abc import AsyncIterator, Iterator
from contextlib import nullcontext

import pytest

from hearth.config import Settings
from hearth.engine import Engine
from hearth.engine.pdf.reader import _parse_pdf
from hearth.models import Document, ScrapeOptions
from hearth.output.render import render_document
from hearth.raw_resource import RawResource
from hearth.reading.focus import focused
from hearth.request_context import client_scope
from tests.support.pdf_builder import PdfBuilder
from tests.support.slow_file import SlowFile, padded_pdf, slow_file

PAGES = 60  # 3 MB: 7.5 seconds at the server's speed.
SHORT = ScrapeOptions(timeout_s=6)
LONG = ScrapeOptions(timeout_s=30)
FAST = 50_000_000.0


@pytest.fixture(autouse=True)
def short_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """The end of a small file in proportion, so that the calls can be short."""
    monkeypatch.setattr("hearth.engine.direct.unfinished._END_BYTES", 16_000)


@pytest.fixture(autouse=True)
def one_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """These files are to stay unfinished; test_second_connection.py has the help they would get."""
    monkeypatch.setattr("hearth.engine.direct.second_connection._LOOK_S", 1e9)


@pytest.fixture(autouse=True)
def parser_in_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Starting the parser's own process can take seconds on a busy machine. The gap crosses to
    that process in test_pdf_gap.py."""

    def read(
        raw: RawResource, *, deadline: float, first_page: int, searching: bool, **_: object
    ) -> Document:
        return _parse_pdf(raw, first_page, 30, searching=searching)

    monkeypatch.setattr("hearth.engine.direct.resources.read_pdf", read)


@pytest.fixture(scope="module")
def body() -> bytes:
    return padded_pdf(PAGES)


@pytest.fixture
def site(body: bytes) -> Iterator[SlowFile]:
    with slow_file(body) as file:
        yield file


@pytest.fixture
async def engine() -> AsyncIterator[Engine]:
    settings = Settings(
        policy_defaults={
            "allow_private_hosts": True,
            "default_min_interval_s": 0,
            "default_jitter_s": 0,
        },
        http_first={"enabled": False},
    )
    async with Engine(settings) as engine:
        yield engine


def shown(document: Document) -> list[int]:
    """The pages of a reading, each checked to hold its whole line."""
    parts = re.split(r"^<!-- page (\d+) -->$", document.markdown, flags=re.MULTILINE)
    pages = dict(zip(map(int, parts[1::2]), parts[2::2], strict=True))
    for page, text in pages.items():
        assert text.strip() == f"Sheet {page} lists the harbour lamps in order."
    return list(pages)


def timed_out(document: Document) -> bool:
    assert document.block is not None and document.markdown == ""
    return document.block.kind == "timeout" and "still downloading" in document.block.evidence


async def test_the_pages_that_are_here_then_only_the_rest(site: SlowFile, engine: Engine) -> None:
    first = await engine.scrape(site.url(), SHORT)
    pages = shown(first)
    assert first.ok and pages == list(range(1, len(pages) + 1)) and 5 < len(pages) < PAGES
    text = render_document(first)
    assert f"only pages 1-{len(pages)} of {PAGES} were read; the later pages had not" in text
    assert f"first_page={len(pages) + 1}" in text and "the next call downloads the rest" in text
    assert re.search(r"Unfinished download: \d\.\d of 3\.0 MB", text)
    assert site.asked[0] is None and len(site.asked) == 2  # The file, then its end.

    site.speed = FAST
    rest = await engine.scrape(site.url(), LONG.model_copy(update={"first_page": pages[-1] + 1}))
    assert shown(rest) == list(range(pages[-1] + 1, PAGES + 1))
    assert "pdf_unfinished" not in rest.diagnostics.warnings
    asked = re.fullmatch(r"bytes=(\d+)-(\d+)", site.asked[2] or "")
    end = re.fullmatch(r"bytes=(\d+)-(\d+)", site.asked[1] or "")
    assert asked and end and int(asked[1]) > 500_000 and int(asked[2]) + 1 == int(end[1])
    # The file is whole now: another reading of it asks the site nothing.
    whole = await engine.scrape(site.url(), LONG.model_copy(update={"first_page": 2}))
    assert shown(whole) == list(range(2, PAGES + 1))
    assert len(site.asked) <= 4


async def test_a_part_does_not_stand_for_the_file(site: SlowFile, engine: Engine) -> None:
    first = await engine.scrape(site.url(), SHORT)
    assert first.ok and len(shown(first)) < PAGES
    site.speed = FAST
    again = await engine.scrape(site.url(), LONG)
    assert not again.cached and len(shown(again)) == PAGES


async def test_a_changed_file_is_never_mixed_with_the_old_one(
    site: SlowFile, engine: Engine
) -> None:
    assert (await engine.scrape(site.url(), SHORT)).ok
    site.body, site.tag = padded_pdf(PAGES, "station"), '"two"'
    site.speed = FAST
    after = await engine.scrape(site.url(), LONG)
    assert after.ok and "harbour" not in after.markdown
    assert after.markdown.count("station") == PAGES


async def test_an_answer_from_another_version_is_downloaded_again(
    site: SlowFile, engine: Engine
) -> None:
    assert (await engine.scrape(site.url(), SHORT)).ok

    class Any(str):  # A server that ignores If-Range and sends the part of its new file.
        def __eq__(self, other: object) -> bool:
            return True

        __hash__ = str.__hash__

    site.body, site.tag, site.speed = padded_pdf(PAGES, "station"), Any('"two"'), FAST
    after = await engine.scrape(site.url(), LONG)
    assert "harbour" not in after.markdown and after.markdown.count("station") == PAGES
    assert site.asked[-1] is None


@pytest.mark.parametrize("without", ["ranges", "validator", "opening"])
async def test_a_file_that_cannot_be_continued_ends_as_before(
    body: bytes, engine: Engine, without: str
) -> None:
    locked = PdfBuilder()
    for _ in range(20):
        locked.page().text(72, 72, "\n".join(["A closed lamp list. " * 100] * 80), size=4)
    with slow_file(locked.build(password="key") if without == "opening" else body) as site:
        site.ranges = without != "ranges"
        site.tag = "" if without == "validator" else site.tag
        assert timed_out(await engine.scrape(site.url(), SHORT))
        assert len(site.asked) == (1 if without == "validator" else 2)


async def test_a_no_store_file_is_held_for_its_own_session_only(
    site: SlowFile, engine: Engine
) -> None:
    site.headers = {"Cache-Control": "no-store"}
    for session, resumes in ((None, None), (1, "true")):
        with client_scope(session) if session else nullcontext():
            first = await engine.scrape(site.url(), SHORT)
        assert first.ok and first.meta.get("pdf_resumes") == resumes
        assert ("starts the download again" in render_document(first)) is (resumes is None)
    site.asked.clear()
    site.speed = FAST
    with client_scope(2):
        assert len(shown(await engine.scrape(site.url(), LONG))) == PAGES
    assert site.asked == [None]
    with client_scope(1):
        assert len(shown(await engine.scrape(site.url(), LONG))) == PAGES
    assert (site.asked[-1] or "").startswith("bytes=")


async def test_a_query_says_which_pages_it_searched(site: SlowFile, engine: Engine) -> None:
    with focused("lighthouse keeper", 4000):
        document = await engine.scrape(site.url(), SHORT)
    last = len(shown(document))
    text = render_document(document, query="lighthouse keeper")
    assert f"only pages 1-{last} of {PAGES} were searched for the query" in text
    assert "searched all" not in text and f"first_page={last + 1}" in text


async def test_a_file_that_arrives_in_time_is_asked_for_once(
    site: SlowFile, engine: Engine
) -> None:
    site.speed = 750_000  # Four of the six seconds, past the point where a slower one stops.
    document = await engine.scrape(site.url(), SHORT)
    assert len(shown(document)) == PAGES and site.asked == [None]
    assert not {"pdf_partial", "pdf_unfinished"} & set(document.diagnostics.warnings)
