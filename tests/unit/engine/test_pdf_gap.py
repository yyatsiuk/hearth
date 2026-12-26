"""Pages of a file with a gap: those wholly here, exactly as in the whole file, and no other."""

from datetime import UTC, datetime
from email.utils import format_datetime

import pytest

from hearth.engine.direct.unfinished import UnfinishedFiles, validator
from hearth.engine.pdf.reader import read_pdf
from hearth.raw_resource import RawResource
from tests.support.slow_file import padded_pdf


def part(body: bytes, first: int, last: int) -> RawResource:
    return RawResource(
        "https://example.com/lamps.pdf",
        "https://example.com/lamps.pdf",
        200,
        {"content-type": "application/pdf"},
        body[:first] + bytes(last - first) + body[last:],
        datetime.now(UTC),
        missing=(first, last),
    )


@pytest.mark.parametrize("share", [0.05, 0.31, 0.5, 0.77])
def test_only_pages_before_the_gap_are_read(share: float) -> None:
    body = padded_pdf(12, padding=9_000)
    first = int(len(body) * share)
    starts = [body.index(b"(Sheet %d " % n) for n in range(1, 13)]
    here = sum(start + 9_100 < first for start in starts)
    document = read_pdf(part(body, first, len(body) - 2_000))
    lines = [f"Sheet {n} lists" for n in range(1, 13) if f"Sheet {n} lists" in document.markdown]
    # A page that ends just before the gap may be left out: PDFium reads in blocks.
    assert len(lines) in {here, max(0, here - 1)}
    assert lines == [f"Sheet {n} lists" for n in range(1, len(lines) + 1)]
    assert document.ok is bool(lines)


def test_a_gap_in_the_table_of_objects_gives_no_pages() -> None:
    body = padded_pdf(6, padding=2_000)
    document = read_pdf(part(body, len(body) // 2, len(body) - 60))
    assert not document.ok and document.saved_path is None and document.markdown == ""


def test_only_a_strong_validator_joins_two_answers() -> None:
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    dates = {
        "date": format_datetime(now, usegmt=True),
        "last-modified": format_datetime(now.replace(hour=9), usegmt=True),
    }
    assert validator({"etag": '"a1"', **dates}) == '"a1"'
    assert validator(dates) == dates["last-modified"]
    assert validator({"etag": 'W/"a1"', **dates}) is None
    assert validator({**dates, "last-modified": dates["date"]}) is None
    assert validator({"last-modified": dates["last-modified"]}) is None


async def test_what_is_held_is_bounded_in_size_and_time(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr("hearth.engine.direct.unfinished._HELD_BYTES", 5_000)
    monkeypatch.setattr("hearth.engine.direct.unfinished.time.monotonic", lambda: clock[0])
    files = UnfinishedFiles(60)
    urls = [f"https://example.com/{n}.pdf" for n in range(3)]
    for url in urls:
        assert files.keep(url, part(bytes(2_000), 500, 1_000))
    assert [files.held(url) is not None for url in urls] == [False, True, True]
    clock[0] += 61
    assert files.held(urls[2]) is None
    assert not UnfinishedFiles(0).keep(urls[0], part(bytes(2_000), 500, 1_000))
    files.close()
