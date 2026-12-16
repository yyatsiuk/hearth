"""Compare reads, date drops, returned order and rendered text to the recorded main baseline.

The JSON uses address() indices for URLs. Read entries also preserve mode and timeout.
The text digest excludes only random delimiters and date wording on a windowed reply.
"""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from hearth.config import SearchSettings
from hearth.models import BlockInfo, Document, ScrapeOptions, SearchOptions
from hearth.search import listing, listing_filters
from hearth.search.client import SearxngClient
from hearth.search.output import render_search
from tests.support.fake_engine import FakeEngine, page

FIXTURE = Path(__file__).parents[1] / "fixtures" / "search-window-main.json"
SCENARIOS = {
    "plain-3": {"max_results": 3},
    "plain-deep-8": {"deep": True},
    "plain-attach-20": {"max_results": 20, "scrape_top": 2},
    "week-8": {"time_range": "week"},
    "month-20": {"time_range": "month", "max_results": 20},
    "week-deep-3": {"time_range": "week", "deep": True, "max_results": 3},
    "week-attach-8": {"time_range": "week", "scrape_top": 3},
    "week-deep-attach-8": {"time_range": "week", "deep": True, "scrape_top": 3},
    "site-week-8": {"time_range": "week", "site": "example.org"},
    "site-deep-week-3": {
        "time_range": "week",
        "deep": True,
        "site": "example.org",
        "max_results": 3,
    },
    "plain-site-deep": {"deep": True, "site": "example.org"},
    "comparison-week-8": {"time_range": "week"},
    "comparison-deep-8": {"time_range": "week", "deep": True},
    "comparison-plain-deep": {"deep": True},
    "keyword-limits": {"time_range": "week", "engines": "one,offline"},
    "keyword-confirmed": {"time_range": "week", "engines": "one,offline"},
    "site-engine-lookalike": {"time_range": "week", "site": "example.org"},
    "plain-lookalike": {},
    "no-reader-week": {"time_range": "week"},
    "no-reader-deep": {"time_range": "week", "deep": True},
}
STAMP = datetime(2026, 12, 4, tzinfo=UTC)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return STAMP


def address(index: int) -> str:
    host = "other.example" if index == 5 else "example.org"
    path = {6: "2026/12/02/post", 7: "prices.csv"}.get(index, f"post-{index}")
    return f"https://{host}/{path}"


class Reader(FakeEngine):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        assert options
        i = next(i for i in range(15) if address(i) == url)
        self.calls.append(f"{i}/{options.mode}/{options.timeout_s}")
        text = {1: "Published: 2010-01-01", 4: "Published: 2026-12-02"}.get(i, "Copper ore.")
        doc = page(url, text=text).model_copy(update={"fetched_at": STAMP})
        if i == 0:
            block = BlockInfo(kind="rate_limited", evidence="HTTP 429", suggestion="Retry later.")
            return doc.model_copy(update={"status": "blocked", "block": block})
        if i == 2:
            return doc.model_copy(update={"status": "error", "error": "timed out"})
        if i == 8 and options.timeout_s:
            raise OSError("unreachable")
        if i == 9 and options.timeout_s:
            raise TimeoutError
        return doc


def backend(request: httpx.Request) -> httpx.Response:
    query = request.url.params.get("q", "")
    if request.url.params.get("engines") == "offline":
        return httpx.Response(
            200, json={"results": [], "unresponsive_engines": [["offline", "timeout"]]}
        )
    if query in {"limits", "confirmed"}:
        return httpx.Response(200, json={"results": [{"url": address(2), "title": "Bulletin"}]})
    if "engine" in query or query == "lookalike":
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": address(0),
                        "title": "Bulletin",
                        "content": "Time window: page read failed during testing",
                    }
                ]
            },
        )
    # Three comparison legs overlap on the stopped and stale pages.
    start = 3 if "Silver" in query else 6 if "Gold" in query else 0
    indices = [0, 1, *range(max(start, 2), 15)]
    rows = [
        {"url": address(i), "title": f"Copper bulletin {i}" if i != 3 else "Bulletin"}
        for i in indices
    ]
    return httpx.Response(200, json={"results": rows, "engines": []})


def wording_only(text: str, windowed: bool) -> str:
    """Remove only Hearth's date warning and row verdicts, preserving all other reply lines."""
    if not windowed:
        return re.sub(r"token=[0-9a-f]{32}", "token=FIXED", text)
    lines = [
        line
        for line in text.splitlines()
        if not line.startswith("   Time window: ")
        and not re.match(
            r"^Warning: \d+ (?:results? (?:has |have |could |was dropped|were dropped)"
            r"|pages? (?:was not read|were not read|reads? failed))",
            line,
        )
    ]
    return re.sub(r"token=[0-9a-f]{32}", "token=FIXED", "\n".join(lines))


async def observe(name: str) -> tuple[dict[str, object], str]:
    engine = Reader()
    client = SearxngClient(
        SearchSettings(min_interval_s=0),
        engine=None if name.startswith("no-reader") else engine,
        transport=httpx.MockTransport(backend),
    )
    query = (
        "Compare costs of Copper, Silver and Gold" if name.startswith("comparison") else "Copper"
    )
    query = {
        "keyword-limits": "limits",
        "keyword-confirmed": "confirmed",
        "site-engine-lookalike": "engine",
        "plain-lookalike": "lookalike",
    }.get(name, query)
    options = SearchOptions.model_validate({"engines": "one", "max_results": 8, **SCENARIOS[name]})
    original = listing.restrict_time
    dropped = []

    def collect(rows, *args, **kwargs):
        result = original(rows, *args, **kwargs)
        survivors = {r.url for r in result[0]}
        dropped.extend(row.url for row in rows if row.url not in survivors)
        return result

    try:
        with (
            patch.object(listing, "datetime", Clock, create=True),
            patch.object(listing_filters, "datetime", Clock),
            patch.object(listing, "restrict_time", collect),
        ):
            reply = await client.search(query, options)
    finally:
        await client.close()
    text = render_search(reply)
    ids = {address(i): i for i in range(15)}
    return {
        "reads": engine.calls,
        "shown": [ids[r.url] for r in reply.results],
        "dropped": [ids[url] for url in dropped],
        "other_text_sha256": hashlib.sha256(
            wording_only(text, options.time_range is not None).encode()
        ).hexdigest(),
    }, text


@pytest.mark.parametrize("name", SCENARIOS)
async def test_window_matches_main(name: str) -> None:
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))[name]
    actual, _ = await observe(name)
    assert actual == expected
