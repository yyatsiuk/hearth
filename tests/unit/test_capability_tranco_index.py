"""B1's Tranco frame is the latest list published at or before the draw time.

Tranco creates the list for day D at about 22:00 UTC on D. Before then its date API answers
HTTP 404 with {"available": false} (checked 2026-12-07 at 10:25 UTC).
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from evals.capability.network import Network, Page, PoolError, Rules
from evals.capability.pools_index import Index

DATE_API = re.compile(r"https://tranco-list\.eu/api/lists/date/(\d{4}-\d{2}-\d{2})")
DOWNLOAD = re.compile(r"https://tranco-list\.eu/download/(\w+)/full")
UNPUBLISHED = (404, {"available": False})
DRAW_TIME = datetime(2026, 12, 7, 10, 25, tzinfo=UTC)


def published(list_id: str, created_on: str) -> tuple[int, dict[str, Any]]:
    return 200, {"list_id": list_id, "available": True, "created_on": created_on}


class FakeTranco(Network):
    """Answers Tranco's date API and list download, and rejects any other request."""

    def __init__(self, root: Path, lists: dict[str, tuple[int, dict[str, Any]]]) -> None:
        super().__init__(root, Rules((), frozenset()))
        self.lists = lists
        self.dates: list[str] = []
        self.downloads: list[str] = []

    def get(
        self,
        url: str,
        *,
        cache: bool = True,
        limit: int = 150_000_000,
        browser_ua: bool = False,
        expect_json: bool = False,
    ) -> Page:
        if match := DATE_API.fullmatch(url):
            self.dates.append(match.group(1))
            status, body = self.lists.get(match.group(1), UNPUBLISHED)
            return Page(url, status, {}, json.dumps(body).encode())
        match = DOWNLOAD.fullmatch(url)
        assert match, f"unexpected request {url}"
        self.downloads.append(match.group(1))
        rows = "".join(f"{rank},site-{rank}.example\n" for rank in range(1, 5_003))
        return Page(url, 200, {}, rows.encode())


def test_a_draw_before_the_day_list_exists_uses_the_previous_day(tmp_path: Path) -> None:
    net = FakeTranco(
        tmp_path,
        {
            "2026-12-06": published("LIST6", "2026-12-06T22:00:02.337491"),
            "2026-12-05": published("LIST5", "2026-12-05T22:00:01.104230"),
        },
    )
    candidates = Index(net, DRAW_TIME).tranco()
    assert net.dates == ["2026-12-07", "2026-12-06"]
    assert net.downloads == ["LIST6"]
    assert len(candidates) == 5_000
    assert {c.kind for c in candidates} == {"tranco"}
    assert candidates[0].url == "https://site-1.example/"


@pytest.mark.parametrize(
    ("as_of", "chosen"),
    [
        (datetime(2026, 12, 7, 21, 0, tzinfo=UTC), "LIST6"),
        (datetime(2026, 12, 7, 22, 0, 2, 337491, tzinfo=UTC), "LIST7"),
    ],
)
def test_a_list_created_after_the_draw_time_is_skipped(
    tmp_path: Path, as_of: datetime, chosen: str
) -> None:
    net = FakeTranco(
        tmp_path,
        {
            "2026-12-07": published("LIST7", "2026-12-07T22:00:02.337491"),
            "2026-12-06": published("LIST6", "2026-12-06T22:00:02.337491"),
        },
    )
    Index(net, as_of).tranco()
    assert net.downloads == [chosen]


@pytest.mark.parametrize("answer", [(403, {"detail": "Forbidden"}), (404, {"detail": "Not found"})])
def test_any_other_error_stops_the_draw(tmp_path: Path, answer: tuple[int, dict[str, Any]]) -> None:
    net = FakeTranco(tmp_path, {"2026-12-07": UNPUBLISHED, "2026-12-06": answer})
    with pytest.raises(PoolError, match=f"HTTP {answer[0]}"):
        Index(net, DRAW_TIME).tranco()
    assert net.dates == ["2026-12-07", "2026-12-06"]
    assert net.downloads == []


def test_no_list_in_seven_days_stops_the_draw(tmp_path: Path) -> None:
    net = FakeTranco(tmp_path, {})
    with pytest.raises(PoolError, match="7 days"):
        Index(net, DRAW_TIME).tranco()
    assert net.dates == [f"2026-12-0{day}" for day in range(7, 0, -1)]
    assert net.downloads == []
