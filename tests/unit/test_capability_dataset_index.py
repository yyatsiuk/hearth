"""B3 draws data files from a national CKAN catalogue that still serves the action API.

catalog.data.gov retired its CKAN API in 2026 (every /api/3/action path answers 404), so
the frame moved to data.gov.au, which runs CKAN and keeps the resource-format facet.
"""

import random
from datetime import date
from pathlib import Path
from typing import Any

from evals.capability.network import Network, Rules
from evals.capability.pools_index import Index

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

    def api(self, url: str, **query: Any) -> Any:
        assert url == ENDPOINT
        assert query["fq"] == 'res_format:"CSV"' and query["sort"] == "id asc"
        if query["rows"] == 0:
            assert set(query) == {"fq", "sort", "rows"}
            return {"success": True, "result": {"count": len(DATASETS), "results": []}}
        assert set(query) == {"fq", "sort", "rows", "start"} and query["rows"] == 1
        self.starts.append(query["start"])
        found = DATASETS[query["start"] : query["start"] + 1]
        return {"success": True, "result": {"count": len(DATASETS), "results": found}}


def test_every_offset_is_drawn_once_with_a_matching_file(tmp_path: Path) -> None:
    index = FakeCatalogue(tmp_path)
    drawn = list(index.datasets("csv", random.Random(1)))
    assert sorted(index.starts) == [0, 1, 2]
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
