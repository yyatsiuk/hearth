"""Report a host's requested pause when a read cannot wait for it."""

import math
from datetime import UTC, datetime

from hearth.models import BlockInfo, Document


def _pause_block(host: str, reset: float, now: datetime) -> BlockInfo:
    try:
        end = datetime.fromtimestamp(math.ceil(reset), UTC)
        until = end.strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        # Retry-After can exceed the calendar's range. Keep the entire pause.
        until = "beyond year 9999 UTC"
    seconds = math.ceil(reset - now.timestamp())
    when = f"in {seconds} s" if seconds > 0 else "reported pause has ended"
    return BlockInfo(
        kind="rate_limited",
        evidence=f"{host} limited requests until {until} ({when}).",
        suggestion=(
            "Use another source or come back after the pause ends."
            if seconds > 0
            else "Use another source or read the page now."
        ),
    )


def reported_pause(document: Document, now: datetime) -> BlockInfo | None:
    """Recompute the countdown when an earlier batch row or saved search is displayed."""
    host = document.meta.get("host_pause_host")
    if not host or not document.block or document.block.kind != "rate_limited":
        return None
    try:
        reset = float(document.meta["host_pause_until"])
    except (KeyError, ValueError):
        return None
    return _pause_block(host, reset, now) if math.isfinite(reset) else None


class HostCooldown(PermissionError):
    """The host's requested pause outlasts this read. No request was sent."""

    def __init__(self, host: str, remaining_s: float) -> None:
        self.observed = datetime.now(UTC)
        self.host = host
        self.reset = self.observed.timestamp() + remaining_s
        self.block = _pause_block(host, self.reset, self.observed)
        super().__init__(self.block.evidence)

    def describe(self, document: Document) -> Document:
        meta = {**document.meta, "host_pause_until": str(self.reset), "host_pause_host": self.host}
        return document.model_copy(update={"block": self.block, "meta": meta})

    def document(self, url: str) -> Document:
        return self.describe(
            Document(
                url=url,
                final_url=url,
                status="blocked",
                fetched_at=self.observed,
            )
        )
