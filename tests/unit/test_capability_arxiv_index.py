"""The arXiv frame is listed by day because the API refuses pages that start at 10,000."""

import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from evals.capability.network import Network, Page, PoolError, Rules, plain_interval
from evals.capability.pools_index import Index

PER_DAY = 1_500
ATOM = "http://www.w3.org/2005/Atom"
SEARCH = "http://a9.com/-/spec/opensearch/1.1/"


def _feed(ids: list[str], total: int) -> bytes:
    entries = "".join(f"<entry><id>http://arxiv.org/abs/{i}</id></entry>" for i in ids)
    return (
        f'<feed xmlns="{ATOM}" xmlns:opensearch="{SEARCH}">'
        f"<opensearch:totalResults>{total}</opensearch:totalResults>{entries}</feed>"
    ).encode()


class FakeArxiv(Index):
    """Serves a synthetic listing with the real API's deep-paging refusal."""

    def __init__(self, root: Path, as_of: datetime) -> None:
        super().__init__(Network(root, Rules.read(())), as_of)
        self.starts: list[int] = []

    def source(self, url: str) -> Page:
        query = parse_qs(urlsplit(url).query)
        start, size = int(query["start"][0]), int(query["max_results"][0])
        self.starts.append(start)
        if start >= 10_000:
            raise PoolError("HTTP 500; pause and retry with the same seed")
        low, high = re.findall(r"\d{12}", query["search_query"][0])
        days = [
            d
            for d in range(int(low[:8]), int(high[:8]) + 1)
            if 1 <= int(str(d)[6:]) <= 31 and 1 <= int(str(d)[4:6]) <= 12
        ]
        ids = [f"{d}.{n:05}" for d in days for n in range(PER_DAY)]
        return Page(
            url=url, status=200, headers={}, body=_feed(ids[start : start + size], len(ids))
        )


def test_arxiv_lists_the_whole_window_without_deep_pages(tmp_path: Path) -> None:
    index = FakeArxiv(tmp_path, datetime(2026, 12, 7, 8, 35, tzinfo=UTC))
    candidates = index.arxiv()
    ids = [c.url.rsplit("/", 1)[1] for c in candidates]
    assert len(ids) == len(set(ids))
    assert len(ids) >= 30 * PER_DAY
    assert ids == sorted(ids)
    assert max(index.starts) < 10_000


def test_arxiv_api_requests_are_three_seconds_apart() -> None:
    rules = Rules.read(())
    assert plain_interval("export.arxiv.org", rules) == 3.0
    assert plain_interval("www.rfc-editor.org", rules) == 2.0
