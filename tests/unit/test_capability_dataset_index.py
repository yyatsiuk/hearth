"""B3 draws data files from a national CKAN catalogue that still serves the action API.

catalog.data.gov retired its CKAN API in 2026 (every /api/3/action path answers 404), so
the frame moved to data.gov.au, which runs CKAN and keeps the resource-format facet.
"""

import json
import random
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from evals.capability.network import Network, Page, Rules
from evals.capability.pools_index import CATALOGUE_PAGE, Index

ENDPOINT = "https://data.gov.au/data/api/3/action/package_search"
DATASETS = [
    {"id": "a", "resources": [{"format": "CSV", "url": "https://files.example/a.csv"}]},
    {"id": "b", "resources": [{"format": "PDF", "url": "https://files.example/b.pdf"}]},
    {
        "id": "c",
        "resources": [
            {"format": "csv", "url": "https://files.example/c2.csv"},
            {"format": "CSV", "url": "https://files.example/c1.csv"},
            {"format": "CSV", "url": ""},
        ],
    },
]


class FakeCatalogue(Index):
    """Answers package_search as CKAN does and rejects any other request shape."""

    def __init__(self, root: Path) -> None:
        super().__init__(Network(root, Rules.read(frozenset())), date(2026, 12, 7))
        self.starts: list[int] = []
        self.pages: list[int] = []

    def api(self, url: str, **query: Any) -> Any:
        assert url == ENDPOINT
        assert query["fq"] == 'res_format:"CSV"' and query["sort"] == "id asc"
        if query["rows"] == 0:
            # The frame's count, or a page's fresh count under its own URL.
            assert set(query) in ({"fq", "sort", "rows"}, {"fq", "sort", "rows", "start"})
            return {"success": True, "result": {"count": len(DATASETS), "results": []}}
        assert set(query) == {"fq", "sort", "rows", "start"} and query["rows"] == 1
        self.starts.append(query["start"])
        found = DATASETS[query["start"] : query["start"] + 1]
        return {"success": True, "result": {"count": len(DATASETS), "results": found}}

    def source(self, url: str, **kwargs: Any) -> Page:
        # A page of the catalogue: the same filter and order, CATALOGUE_PAGE records from start.
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        assert parts._replace(query="").geturl() == ENDPOINT
        assert list(query) == ["fq", "sort", "rows", "start"]
        assert query["fq"] == 'res_format:"CSV"' and query["sort"] == "id asc"
        assert int(query["rows"]) == CATALOGUE_PAGE
        start = int(query["start"])
        self.pages.append(start)
        found = DATASETS[start : start + CATALOGUE_PAGE]
        body = {"success": True, "result": {"count": len(DATASETS), "results": found}}
        return Page(url, 200, {}, json.dumps(body).encode())


def test_every_offset_is_drawn_once_with_a_matching_file(tmp_path: Path) -> None:
    index = FakeCatalogue(tmp_path)
    drawn = list(index.datasets("csv", random.Random(1)))
    # One page holds every offset: no one-record request is sent (2026-12-13).
    assert index.starts == []
    assert index.pages == [0, 0, 0]
    assert sorted(c.kind for c in drawn) == ["csv", "csv", "missing-resource"]
    files = {c.url for c in drawn if c.kind == "csv"}
    assert "https://files.example/a.csv" in files
    assert len(files - {"https://files.example/a.csv"}) == 1
    assert files <= {
        "https://files.example/a.csv",
        "https://files.example/c1.csv",
        "https://files.example/c2.csv",
    }
    missing = next(c.url for c in drawn if c.kind == "missing-resource")
    assert missing.startswith(ENDPOINT + "?")
