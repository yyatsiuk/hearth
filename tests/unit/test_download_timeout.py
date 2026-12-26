"""A read that runs out of time while its file arrives says how far the download got."""

import time

import httpx
import pytest

from hearth.engine.direct.client import _read_body
from hearth.reading.request_budget import RequestBudget
from hearth.reading.timing import Download, ReadTiming, timeout_step

MB = 1_000_000


def arriving(arrived: int, total: int | None, seconds: float) -> ReadTiming:
    timing = ReadTiming()
    timing.file = Download(bytes(arrived), total, time.monotonic() - seconds)
    return timing


def test_the_reply_says_how_much_arrived_and_how_long_the_file_needs() -> None:
    timing = arriving(10 * MB, 30 * MB, 20)
    evidence = timing.describe_timeout("Read timed out: the page showed no text")
    assert evidence.startswith(
        "Read timed out: the file was still downloading, 10.0 of 30.0 MB had arrived ("
    )
    step = timeout_step(timing)
    assert "about 60 s" in step and "timeout_s" in step and "another source" not in step


def test_a_file_too_slow_for_the_longest_limit_is_said_to_be() -> None:
    step = timeout_step(arriving(2 * MB, 40 * MB, 20))
    assert "about 400 s" in step and "more than the 120 s limit" in step


def test_a_file_of_unknown_size_gets_no_estimate() -> None:
    timing = arriving(3 * MB, None, 20)
    assert "3.0 MB had arrived" in timing.describe_timeout("Read timed out")
    assert "about" not in timeout_step(timing)


class _Stalls(httpx.AsyncByteStream):
    def __init__(self, stall: bool) -> None:
        self.stall = stall

    async def __aiter__(self):
        yield b"%PDF-1.7 " + bytes(100_000)
        if self.stall:
            raise TimeoutError


@pytest.mark.parametrize("stall", [True, False])
async def test_reading_a_file_keeps_its_progress_only_while_it_is_unfinished(stall: bool) -> None:
    response = httpx.Response(
        200,
        headers={"content-type": "application/pdf", "content-length": "500000"},
        stream=_Stalls(stall),
        request=httpx.Request("GET", "https://example.org/report.pdf"),
    )
    async with RequestBudget(30, exclude_queue=False) as budget:
        if stall:
            with pytest.raises(TimeoutError):
                await _read_body(response, None)
            assert budget.timing.file is not None
            assert (len(budget.timing.file.body), budget.timing.file.total) == (65536, 500000)
        else:
            await _read_body(response, None)
            assert budget.timing.file is None
