"""A B3 data file that does not download is a rejected candidate, not a stopped draw.

PROTOCOL B3 requires each file to download. data.gov.au resources answered HTTP 403 for 4 and
HTTP 202 for 4 of 15 drawn CSV candidates (2026-12-07); each stopped the draw, and the cached
reply stopped it again on every resume. Index and API replies keep stopping the draw.
"""

from pathlib import Path

import pytest
from evals.capability.network import Network, Page, PoolError, Reject, Rules
from evals.capability.pools import checked_file, data_file

URL = "https://tables.example/items.csv"


class Fixed(Network):
    def __init__(self, root: Path, status: int) -> None:
        super().__init__(root, Rules((), frozenset()))
        self.status = status

    def get(
        self,
        url: str,
        *,
        cache: bool = True,
        limit: int = 150_000_000,
        browser_ua: bool = False,
        expect_json: bool = False,
    ) -> Page:
        return Page(url, self.status, {}, b"id,value\n1,a\n")


@pytest.mark.parametrize("status", [202, 401, 403])
def test_a_data_file_that_does_not_download_is_rejected(tmp_path: Path, status: int) -> None:
    with pytest.raises(Reject, match="data file not downloadable") as caught:
        data_file(Fixed(tmp_path, status), URL, fresh=False)
    assert caught.value.plain_status == status


def test_a_missing_data_file_is_gone_and_a_downloaded_one_is_read(tmp_path: Path) -> None:
    with pytest.raises(Reject, match="gone"):
        data_file(Fixed(tmp_path, 404), URL, fresh=False)
    assert data_file(Fixed(tmp_path, 200), URL, fresh=False) == b"id,value\n1,a\n"


def test_an_api_reply_that_is_refused_still_stops_the_draw(tmp_path: Path) -> None:
    # A 401, 403 or 451 record without rate-limit evidence is not public, a candidate property
    # (test_capability_record_classification.py); an unfinished reply still stops the draw.
    with pytest.raises(PoolError):
        checked_file(Fixed(tmp_path, 202), "https://api.example/releases", False)
