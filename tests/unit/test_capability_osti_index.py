"""B2 draws DOE technical reports with full text from OSTI.GOV by random offset.

GAO's CDN answers 403 to every automated client, robots.txt included (checked 2026-12-07), so
OSTI.GOV's records API replaced it as B2's government-report frame. The API ignores `sort`, and
`order` switches the reply to XML, so the draw relies on its default order and sends neither.
"""

import json
import random
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from evals.capability.network import Network, Page, PoolError, Rules
from evals.capability.pools_index import Index

ENDPOINT = "https://www.osti.gov/api/v1/records"
RECORDS: list[dict[str, Any]] = [
    {
        "osti_id": "1001",
        "links": [
            {"rel": "citation", "href": "https://www.osti.gov/biblio/1001"},
            {"rel": "fulltext", "href": "https://www.osti.gov/servlets/purl/1001"},
        ],
    },
    {"osti_id": "1002", "links": [{"rel": "citation", "href": "https://www.osti.gov/biblio/1002"}]},
    {
        "osti_id": "1003",
        "links": [{"rel": "fulltext", "href": "https://www.osti.gov/servlets/purl/1003"}],
    },
]


class FakeOsti(Network):
    """Answers the records API as OSTI does and rejects any other request shape."""

    def __init__(self, root: Path, entered_by: str, total: int) -> None:
        super().__init__(root, Rules((), frozenset()))
        self.entered_by = entered_by
        self.total = total
        self.pages: list[int] = []

    def get(
        self,
        url: str,
        *,
        cache: bool = True,
        limit: int = 150_000_000,
        browser_ua: bool = False,
        expect_json: bool = False,
    ) -> Page:
        # Without an Accept header OSTI chose XML or JSON per request (2026-12-07).
        assert expect_json
        parts = urlsplit(url)
        assert f"{parts.scheme}://{parts.netloc}{parts.path}" == ENDPOINT
        assert "sort" not in parts.query and "order" not in parts.query
        query = parse_qs(parts.query, keep_blank_values=True)
        assert set(query) == {"product_type", "has_fulltext", "entry_date_end", "rows", "page"}
        assert query["product_type"] == ["Technical Report"]
        assert query["has_fulltext"] == ["true"]
        assert query["entry_date_end"] == [self.entered_by]
        assert query["rows"] == ["1"]
        page = int(query["page"][0])
        assert page >= 1
        self.pages.append(page)
        found = RECORDS[page - 1 : page]
        # The API reports the frame size only in this header; the body is one page of records.
        headers = {"x-total-count": str(self.total), "content-type": "application/json"}
        return Page(url, 200, headers, json.dumps(found).encode())


@pytest.mark.parametrize(
    ("as_of", "entered_by"),
    [(datetime(2026, 12, 7, 10, 25, tzinfo=UTC), "12/06/2026"), (date(2027, 1, 1), "12/31/2026")],
)
def test_every_offset_is_drawn_once_up_to_the_day_before(
    tmp_path: Path, as_of: date | datetime, entered_by: str
) -> None:
    net = FakeOsti(tmp_path, entered_by, total=len(RECORDS))
    drawn = list(Index(net, as_of).stream("osti", random.Random(1)))
    # The first request reads the total from the header; each offset is then fetched once.
    assert sorted(net.pages[1:]) == [1, 2, 3]
    assert sorted(c.kind for c in drawn) == ["missing-resource", "pdf", "pdf"]
    assert {c.url for c in drawn if c.kind == "pdf"} == {
        "https://www.osti.gov/servlets/purl/1001",
        "https://www.osti.gov/servlets/purl/1003",
    }
    missing = next(c.url for c in drawn if c.kind == "missing-resource")
    assert missing.startswith(ENDPOINT + "?") and parse_qs(urlsplit(missing).query)["page"] == ["2"]


def test_an_empty_page_means_the_index_changed(tmp_path: Path) -> None:
    net = FakeOsti(tmp_path, "12/06/2026", total=len(RECORDS) + 1)
    with pytest.raises(PoolError, match="changed during offset sampling"):
        list(Index(net, datetime(2026, 12, 7, 10, 25, tzinfo=UTC)).stream("osti", random.Random(1)))
