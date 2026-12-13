"""Pauses for a candidate's own failed download, kept privately beside the draw journal.

The journal holds one record per attempt and its replay refuses any other record, so each pause
is written to `draw-pauses.jsonl` next to it instead. A 5xx, a timeout or a failed transfer may
recover, so the draw pauses and resumes with the same seed; a file that keeps failing would
otherwise halt the whole draw. Once one candidate has paused this way on at least four attempts
spanning at least 30 minutes, the draw rejects it. A candidate page that answers HTTP 429, to its
render or its own plain read, is recorded here too (pools.LiveSource): the 429 is the page's own
reply, and a quota pause that never counts halted the draw on one such page. So is that page's
own HTTP 403 when the headers report a rate limit: the plain client raises QuotaError, and
counting it as a provider pause retried one candidate for the whole seeded draw (2026-12-10).
So is a video whose machine-translated caption track answers HTTP 429: YouTube serves original
tracks meanwhile, so
the refusal belongs to the video (yt-dlp issue 13831) and halted B7 for over an hour. Every other
quota and rate-limit pause (a provider's or index's 429, including a data file's or PDF's host,
an original caption track's 429 and an exhausted quota), bot checks and vendor pauses raise other
errors and are never recorded here.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from evals.capability.network import Clock, utc_now
from evals.neutral.sample import write_private

KEPT_FAILING = "download kept failing for 30 minutes"
LEAST_PAUSES = 4
LEAST_SPAN = timedelta(minutes=30)
# A candidate is its place in the seeded draw and the URL drawn there.
IDENTITY = ("row", "ordinal", "attempt", "pool", "source_url")


# Benchmark 3's scored draws wait less: a page still answering 429 ten minutes later is
# refusing the reader, and each stubborn page held the whole draw for 30 minutes (2026-12-12).
# Shortened to one retry 3 minutes later (2026-12-12, 50 of 360 questions into the full draw):
# a server error or stalled page waited 5 pauses (13 minutes) per candidate, and three of four
# draw parts sat in such pauses at once. One retry still rides out a passing hiccup.
B3_PAUSES = 2
B3_SPAN = timedelta(minutes=3)


class DownloadPauses:
    def __init__(
        self,
        path: Path,
        clock: Clock = utc_now,
        *,
        least: int = LEAST_PAUSES,
        span: timedelta = LEAST_SPAN,
    ) -> None:
        self.path = path
        self.clock = clock
        self.least = least
        self.span = span
        minutes = int(span.total_seconds() // 60)
        self.reason = (
            KEPT_FAILING if span == LEAST_SPAN else f"download kept failing for {minutes} minutes"
        )
        lines = path.read_bytes().splitlines() if path.exists() else []
        self.records: list[dict[str, Any]] = [json.loads(line) for line in lines]

    def exhausted(self, event: dict[str, Any], reason: str) -> bool:
        """Record this pause; true once the candidate's pauses reach the rejection rule."""
        candidate = {k: event.get(k) for k in IDENTITY}
        record = candidate | {"at": self.clock().isoformat(), "reason": reason}
        self.records = [*self.records, record]
        write_private(self.path, b"".join(json.dumps(r).encode() + b"\n" for r in self.records))
        times = [
            datetime.fromisoformat(r["at"])
            for r in self.records
            if all(r.get(k) == v for k, v in candidate.items())
        ]
        return len(times) >= self.least and max(times) - min(times) >= self.span
