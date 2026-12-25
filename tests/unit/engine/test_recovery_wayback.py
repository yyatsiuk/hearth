"""Route 2: the Internet Archive's copy of the same URL, identified by the URL itself."""

import json
from datetime import UTC, datetime

import pytest

from hearth.engine.archive.wayback import (
    Snapshot,
    availability_url,
    index_url,
    parse_availability,
    parse_index,
    same_page,
    snapshot_of,
    unwrap,
)

PAGE = "https://docs.example.org/en/latest/quickstart/"


def _answer(status: str = "200", original: str = PAGE, timestamp: str = "20261116170239") -> bytes:
    closest = {
        "status": status,
        "available": True,
        "url": f"http://web.archive.org/web/{timestamp}/{original}",
        "timestamp": timestamp,
    }
    return json.dumps({"url": PAGE, "archived_snapshots": {"closest": closest}}).encode()


def test_the_availability_url_encodes_the_whole_page_url() -> None:
    url = availability_url("https://example.org/a?b=1&c=2")
    assert (
        url
        == "https://archive.org/wayback/available?url=https%3A%2F%2Fexample.org%2Fa%3Fb%3D1%26c%3D2"
    )


def test_an_available_capture_is_a_snapshot_with_its_date() -> None:
    snapshot = parse_availability(_answer(), PAGE)
    assert snapshot == Snapshot("20261116170239", PAGE)
    assert snapshot.captured == datetime(2026, 11, 16, 17, 2, 39, tzinfo=UTC)
    # if_ serves the archived page without the Wayback toolbar.
    assert snapshot.page_url == f"https://web.archive.org/web/20261116170239if_/{PAGE}"
    assert snapshot.public_url == f"https://web.archive.org/web/20261116170239/{PAGE}"


@pytest.mark.parametrize(
    "body",
    [
        b'{"url": "x", "archived_snapshots": {}}',
        _answer(status="404"),
        _answer(status="302"),
        # The archive answered for another page: identity is the URL, so this is no copy.
        _answer(original="https://docs.example.org/en/latest/"),
        _answer(timestamp="2026"),
    ],
    ids=["none", "captured_404", "captured_redirect", "other_page", "bad_timestamp"],
)
def test_anything_but_a_200_capture_of_this_url_is_no_snapshot(body: bytes) -> None:
    assert parse_availability(body, PAGE) is None


def test_the_index_is_asked_for_the_newest_good_capture() -> None:
    assert index_url("https://example.org/a?b=1&c=2") == (
        "https://web.archive.org/cdx/search/cdx?url=https%3A%2F%2Fexample.org%2Fa%3Fb%3D1%26c%3D2"
        "&output=json&fl=timestamp,original&filter=statuscode:200&limit=-1"
    )


@pytest.mark.parametrize(
    ("rows", "found"),
    [
        ([["timestamp", "original"], ["20261116170239", PAGE]], Snapshot("20261116170239", PAGE)),
        ([], None),
        ([["timestamp", "original"]], None),
        # The index folds upper and lower case together: another page is no copy of this one.
        ([["timestamp", "original"], ["20261116170239", PAGE.replace("quick", "Quick")]], None),
        ([["timestamp", "original"], ["2026", PAGE]], None),
    ],
    ids=["capture", "none", "names_only", "other_page", "bad_timestamp"],
)
def test_the_index_names_a_capture_of_this_page_only(
    rows: list[list[str]], found: Snapshot | None
) -> None:
    assert parse_index(json.dumps(rows).encode(), PAGE) == found


@pytest.mark.parametrize("body", [b"", b"<html>busy</html>", b'{"error": "busy"}'])
def test_an_index_without_a_readable_answer_is_an_error(body: bytes) -> None:
    with pytest.raises(ValueError):
        parse_index(body, PAGE)


def test_an_invalid_answer_is_an_error() -> None:
    with pytest.raises(ValueError):
        parse_availability(b"<html>busy</html>", PAGE)


@pytest.mark.parametrize(
    ("a", "b", "same"),
    [
        ("https://www.example.org/a/", "http://example.org/a", True),
        ("https://example.org/a?y=2&x=1", "https://example.org/a?x=1&y=2", True),
        ("https://example.org/a#part", "https://example.org/a", True),
        ("https://example.org/a", "https://example.org/b", False),
        ("https://example.org/a?x=1", "https://example.org/a?x=2", False),
        ("https://example.org/a", "https://other.org/a", False),
        # A server reads the bytes it is sent: these are three queries, not one.
        ("https://example.org/a?q=East%20Bay", "https://example.org/a?q=East+Bay", False),
        ("https://example.org/a?q=%E9", "https://example.org/a?q=%EF%BF%BD", False),
        ("https://example.org/a?q=%E9&x=1", "https://example.org/a?x=1&q=%E9", True),
    ],
)
def test_same_page_ignores_only_what_does_not_change_the_page(a: str, b: str, same: bool) -> None:
    assert same_page(a, b) is same


def test_snapshot_of_reads_the_archive_url_a_read_ended_on() -> None:
    assert snapshot_of(f"https://web.archive.org/web/20250101000000if_/{PAGE}") == Snapshot(
        "20250101000000", PAGE
    )
    assert snapshot_of(PAGE) is None


def test_unwrap_returns_links_to_the_pages_own_urls() -> None:
    text = (
        "[next](https://web.archive.org/web/20261116170239/https://docs.example.org/b/) "
        "![x](https://web.archive.org/web/20261116170239im_/https://docs.example.org/x.png) "
        "[keep](https://example.org/web/1/)"
    )
    assert unwrap(text) == (
        "[next](https://docs.example.org/b/) ![x](https://docs.example.org/x.png) "
        "[keep](https://example.org/web/1/)"
    )
