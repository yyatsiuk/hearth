"""A candidate page's own rate-limited 403 counts like its own HTTP 429.

A provider or index reply stays a quota pause. The seeded draw otherwise retried one
page forever (benchmark 2 trial, 2026-12-10).
"""

from __future__ import annotations

import random

import pytest
from evals.capability.network import DownloadFailed, QuotaError
from evals.capability.pools import CANDIDATE_429, LiveSource, checked_page
from evals.capability.pools_index import Candidate


class _Quota:
    def get(self, url: str, **_kwargs: object) -> object:
        raise QuotaError("provider quota exhausted; wait for its reset before resuming")

    def held(self) -> object:
        return _Quiet()


class _Quiet:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> None:
        return None


def test_a_candidate_pages_rate_limited_403_is_its_own_pause() -> None:
    source = LiveSource.__new__(LiveSource)
    source.net = _Quota()  # type: ignore[assignment]
    with pytest.raises(DownloadFailed, match=CANDIDATE_429):
        source._capture(
            "B1",
            1,
            Candidate("https://page.example/a"),
            "https://page.example/a",
            random.Random(0),
            {},
            False,
        )


def test_a_record_reply_stays_a_provider_quota() -> None:
    with pytest.raises(QuotaError, match="provider quota"):
        checked_page(_Quota(), "https://api.example/records", False)  # type: ignore[arg-type]
