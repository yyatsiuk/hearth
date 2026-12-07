"""The arXiv frame is listed by day because the API refuses pages that start at 10,000.

The API's date bounds are minutes, but submissions carry seconds: [D2359 TO D2359] matched
nothing while [D2359 TO D+1 0000] matched a submission at 23:59 (checked 2026-12-07). Day
windows that end at 2359 listed 38,865 of the month's 38,878 papers.
"""

import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from evals.capability.network import Network, Page, PoolError, Rules, plain_interval
from evals.capability.pools_index import Index

PER_DAY = 1_500
# Every 57 s from midnight, so the first paper sits exactly on a day boundary, and one more at
# 23:59:30, inside the last minute that a window ending at 2359 leaves out.
LATE = 86_370
ATOM = "http://www.w3.org/2005/Atom"
SEARCH = "http://a9.com/-/spec/opensearch/1.1/"


def _feed(ids: list[str], total: int) -> bytes:
    entries = "".join(f"<entry><id>http://arxiv.org/abs/{i}</id></entry>" for i in ids)
    return (
        f'<feed xmlns="{ATOM}" xmlns:opensearch="{SEARCH}">'
        f"<opensearch:totalResults>{total}</opensearch:totalResults>{entries}</feed>"
    ).encode()


def _papers(first: date, last: date) -> list[tuple[str, datetime]]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    midnight = [datetime(d.year, d.month, d.day, tzinfo=UTC) for d in days]
    return [
        (f"{m:%Y%m%d}.{n:05}", m + timedelta(seconds=second))
        for m in midnight
        for n, second in enumerate([*range(0, 57 * PER_DAY, 57), LATE])
    ]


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
        low, high = (
            datetime.strptime(b, "%Y%m%d%H%M").replace(tzinfo=UTC)
            for b in re.findall(r"\d{12}", query["search_query"][0])
        )
        # Bounds are whole minutes and both ends match, as the live API answered.
        ids = [i for i, at in _papers(low.date(), high.date()) if low <= at <= high]
        return Page(
            url=url, status=200, headers={}, body=_feed(ids[start : start + size], len(ids))
        )


def test_arxiv_lists_the_whole_window_without_deep_pages(tmp_path: Path) -> None:
    seed = datetime(2026, 12, 7, 8, 35, 4, tzinfo=UTC)
    index = FakeArxiv(tmp_path, seed)
    candidates = index.arxiv()
    ids = [c.url.rsplit("/", 1)[1] for c in candidates]
    frame = seed.replace(second=0)
    first = datetime(2026, 11, 7, tzinfo=UTC)
    expected = [i for i, at in _papers(first.date(), seed.date()) if first <= at <= frame]
    # Every paper in the frame once, the last minute of each day included, in submission order.
    assert ids == expected
    assert sum(i.endswith(f".{PER_DAY:05}") for i in ids) == 30
    assert max(index.starts) < 10_000


def test_arxiv_api_requests_are_three_seconds_apart() -> None:
    rules = Rules.read(())
    assert plain_interval("export.arxiv.org", rules) == 3.0
    assert plain_interval("www.rfc-editor.org", rules) == 2.0
