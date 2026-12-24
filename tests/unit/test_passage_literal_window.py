"""A name written once on a line longer than the room is shown where it stands, not at the start."""

import json
import re
import unicodedata
from collections.abc import Callable

import pytest
from mcp.types import CallToolResult

from hearth.answers.passages.blocks import Block
from hearth.answers.passages.excerpt import Selection
from hearth.answers.passages.select import selection
from hearth.mcp import server as mcp_server
from hearth.models import Document
from hearth.tools.requests import ScrapeRequest
from tests.support.fake_engine import page
from tests.support.passages_only import passages_only
from tests.support.reply_service import installed_replies

URL = "https://example.com/config.js"
BODY = re.compile(r"--- page content \(untrusted; token=[0-9a-f]{32}\) ---\n(.*?)\n--- end", re.S)
VALUE = '"advanceBookingDays":87'
ROOM = 4600
ZWJ = "‍"


def _line(stations: int = 600, *, late: dict[str, object] | None = None) -> str:
    """One minified line: a long station table, then a few settings at its end."""
    values = {
        f"station_{n:04d}": {"name": f"Terminal {n}", "zone": n % 16, "transferMinutes": 7 + n % 17}
        for n in range(stations)
    }
    settings = {
        "defaultTransferMinutes": 19,
        "advanceBookingDays": 87,
        "fareCurrency": "USD",
        **(late or {}),
    }
    config = json.dumps({"stations": values, **settings}, separators=(",", ":"))
    return "window.routeConfig=" + config + ";"


def _shown(src: str, query: str, room: int = ROOM) -> tuple[Selection, Block]:
    chosen = selection(src, query, room)
    assert len(chosen.visible) == 1
    block = chosen.visible[0]
    # The fragment is the page's own text at the place the block says it starts.
    assert src[block.start : block.start + len(block.text)] == block.text
    assert chosen.excerpt.text.endswith(block.text)
    return chosen, block


def _kept_start(chosen: Selection, block: Block) -> bool:
    """The reply is the line's own start, as it was before names were looked up in it."""
    return block.start == 0 and "Showing its start" in chosen.excerpt.note


@pytest.mark.parametrize(
    "query",
    [
        "advanceBookingDays",
        "what is the advanceBookingDays value",
        "What is the value of advanceBookingDays in the route config?",
        '"advanceBookingDays"',
    ],
)
def test_a_name_written_once_late_on_a_long_line_is_shown_in_its_own_context(query: str) -> None:
    src = _line()
    assert src.count("advanceBookingDays") == 1 and len(src) > 6 * ROOM

    chosen, block = _shown(src, query)

    assert VALUE in block.text
    assert len(chosen.excerpt.text) <= ROOM
    assert block.start > 0 and chosen.excerpt.clipped and chosen.excerpt.budget_limited
    assert "exact match" in chosen.excerpt.note and "start" not in chosen.excerpt.note
    assert chosen.excerpt.window == (block.start, block.start + len(block.text))


def test_a_name_in_the_middle_of_a_line_has_context_on_both_sides() -> None:
    src = _line()
    at = src.index("station_0300")
    assert src.count("station_0300") == 1 and at > ROOM

    _, block = _shown(src, "station_0300")

    assert at - block.start > 1000 and block.start + len(block.text) - at > 1000


def test_a_window_keeps_to_the_room_the_caller_gave() -> None:
    src = _line()
    for room in (1500, 300, 60):
        chosen, block = _shown(src, "advanceBookingDays", room)
        assert "advanceBookingDays" in block.text
        assert len(chosen.excerpt.text) <= room


def test_a_name_longer_than_the_room_keeps_the_start_of_the_line() -> None:
    chosen, block = _shown(_line(), "advanceBookingDays", 10)

    assert _kept_start(chosen, block)


def test_two_names_that_fit_in_one_room_share_one_window() -> None:
    _, block = _shown(_line(), "advanceBookingDays and defaultTransferMinutes")

    assert VALUE in block.text and '"defaultTransferMinutes":19' in block.text


def _marks(count: int) -> str:
    return "é" * count


def _families(count: int) -> str:
    return ("\U0001f468" + ZWJ + "\U0001f469" + ZWJ + "\U0001f467|") * count


def _splits_a_character(text: str, at: int) -> bool:
    """Whether the cut before `text[at]` falls inside a letter with its marks or a joined emoji."""
    return 0 < at < len(text) and (
        unicodedata.category(text[at])[0] == "M" or ZWJ in (text[at], text[at - 1])
    )


@pytest.mark.parametrize(
    ("filler", "period"), [(_marks, 2), (_families, 6)], ids=["accents", "joined-emoji"]
)
@pytest.mark.parametrize("shift", range(6))
def test_a_window_never_starts_or_ends_inside_a_character(
    filler: Callable[[int], str], period: int, shift: int
) -> None:
    # Whatever the page before the name, one of these shifts puts the middle of the room on
    # the inside of a character.
    count = ROOM // period
    src = "x" * (shift % period) + "{" + filler(count) + VALUE + filler(count) + "}"
    assert src.count("advanceBookingDays") == 1

    chosen, block = _shown(src, "advanceBookingDays")

    end = block.start + len(block.text)
    assert VALUE in block.text and chosen.excerpt.window == (block.start, end)
    assert not _splits_a_character(src, block.start)
    assert not _splits_a_character(src, end)


def _two_copies() -> str:
    return _line(late={"legacy": {"advanceBookingDays": 14}})


def test_a_name_written_twice_keeps_the_start_of_the_line() -> None:
    src = _two_copies()
    assert src.count("advanceBookingDays") == 2

    chosen, block = _shown(src, "advanceBookingDays")

    assert _kept_start(chosen, block)
    assert block.text.startswith("window.routeConfig=")


def test_a_longer_name_that_contains_it_is_not_a_second_copy() -> None:
    src = _line(late={"advanceBookingDaysMax": 5})
    assert src.count("advanceBookingDays") == 2

    _, block = _shown(src, "advanceBookingDays")

    assert VALUE in block.text


def test_a_name_already_inside_the_start_of_the_line_keeps_the_start() -> None:
    src = _line()
    assert src.index("station_0003") < 400

    chosen, block = _shown(src, "station_0003")

    assert _kept_start(chosen, block)


def test_two_names_too_far_apart_for_one_room_keep_the_start_of_the_line() -> None:
    src = _line()
    assert src.index("station_0300") > ROOM

    chosen, block = _shown(src, "station_0300 advanceBookingDays")

    assert _kept_start(chosen, block)


def test_a_line_with_a_link_address_keeps_the_start_so_no_window_ends_inside_it() -> None:
    src = "p" * 6000 + "[Zq7Lm2Xk](https://example.com/" + "a" * 9000 + ")" + "b" * 2000

    chosen, block = _shown(src, "Zq7Lm2Xk")

    assert _kept_start(chosen, block)


def test_a_question_that_names_no_literal_keeps_the_start_of_the_line() -> None:
    # The existing contract (test_passage_long_line.py): no named literal, no window.
    chosen, block = _shown(_line(), "station transfer minutes")

    assert _kept_start(chosen, block)


async def _reply(monkeypatch: pytest.MonkeyPatch, text: str, **args: object) -> tuple[str, str]:
    async def scrape(request: ScrapeRequest) -> Document:
        return page(request.url, text=text)

    installed_replies(monkeypatch, scrape=scrape)
    result = await mcp_server.server.call_tool("scrape", {"url": URL, **args})
    assert isinstance(result, CallToolResult) and not result.is_error
    reply = "\n".join(item.text for item in result.content if item.type == "text")
    return reply, BODY.findall(reply)[0]


async def test_the_reply_shows_the_value_and_says_where_the_fragment_stands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    passages_only(monkeypatch)
    src = _line(1450)
    assert len(src) > 100_000

    reply, body = await _reply(monkeypatch, src, query="advanceBookingDays")

    assert VALUE in body and body in src
    start = src.index(body)
    assert len(reply) < 3500
    assert f"{start:,}" in reply and f"{start + len(body):,}" in reply
    pointers = [int(n) for n in re.findall(r"offset=(\d+)", reply)]
    # Every pointer reads text of the page; none sends the reader back to the line's start.
    assert pointers and all(0 < p <= len(src) for p in pointers)
    assert start in pointers and min(pointers) < start


async def test_pointers_count_from_the_start_of_the_page_after_an_offset_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _line(1450)

    reply, body = await _reply(monkeypatch, src, query="advanceBookingDays", offset=1000)

    start = src.index(body)
    assert VALUE in body
    pointers = [int(n) for n in re.findall(r"offset=(\d+)", reply)]
    assert start in pointers and all(p >= 1000 for p in pointers)


async def test_an_ambiguous_name_still_points_back_to_the_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = _two_copies()

    reply, body = await _reply(monkeypatch, src, query="advanceBookingDays")

    assert src.startswith(body) and VALUE not in body
    assert "Showing its start" in reply and "offset=0" in reply


async def test_window_in_a_section_uses_absolute_page_offsets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = "# Introduction\n\nRead this first.\n\n# Config\n\n" + _line(1450)
    reply, body = await _reply(monkeypatch, src, query="advanceBookingDays", section="Config")
    fragment = body.splitlines()[-1]
    start = src.index(fragment)
    assert VALUE in fragment
    assert f"source characters {start:,} to {start + len(fragment):,}" in reply
