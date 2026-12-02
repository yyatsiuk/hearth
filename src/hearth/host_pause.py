"""Report a server's requested pause when a read cannot wait for it."""

import math
from datetime import UTC, datetime
from urllib.parse import urlsplit

from hearth.models import BlockInfo, Document

RATE_LIMIT_STEP = "The site is rate limiting requests. Wait before retrying."


def _reset_time(reset: float, *, compact_on: datetime | None = None) -> str:
    try:
        end = datetime.fromtimestamp(math.ceil(reset), UTC)
    except (OverflowError, OSError, ValueError):
        # Retry-After can exceed the calendar's range. Keep the entire pause.
        return "beyond year 9999 UTC"
    if compact_on and end.date() == compact_on.astimezone(UTC).date():
        return end.strftime("%H:%M:%S UTC" if end.second else "%H:%M UTC")
    return end.strftime("%Y-%m-%d %H:%M:%S UTC")


def _pause_block(host: str, address: str | None, reset: float, now: datetime) -> BlockInfo:
    seconds = math.ceil(reset - now.timestamp())
    when = f"in {seconds} s" if seconds > 0 else "reported pause has ended"
    source = f"Address {address} asked to wait" if address else f"{host} limited requests"
    return BlockInfo(
        kind="rate_limited",
        evidence=f"{source} until {_reset_time(reset)} ({when}).",
        suggestion=(
            "Use another source or come back after the pause ends."
            if seconds > 0
            else "Use another source or read the page now."
        ),
    )


def _reported_reset(document: Document) -> tuple[str, str | None, float] | None:
    host = document.meta.get("host_pause_host")
    if not host or not document.block or document.block.kind != "rate_limited":
        return None
    try:
        reset = float(document.meta["host_pause_until"])
    except (KeyError, ValueError):
        return None
    return (host, document.meta.get("host_pause_address"), reset) if math.isfinite(reset) else None


def reported_pause(document: Document, now: datetime) -> BlockInfo | None:
    """Recompute the countdown when an earlier batch row or saved search is displayed."""
    if pause := _reported_reset(document):
        return _pause_block(*pause, now)
    return None


def pause_receipt(document: Document) -> tuple[str, str] | None:
    """The host that asked for a pause and the short reason for the unread listing."""
    if pause := _reported_reset(document):
        host, address, reset = pause
        scope = "address " if address else ""
        return (
            host,
            f"{scope}rate limited until {_reset_time(reset, compact_on=document.fetched_at)}",
        )
    return None


class HostCooldown(PermissionError):
    """The requested pause outlasts this read. No request was sent."""

    def __init__(self, host: str, remaining_s: float, *, address: str | None = None) -> None:
        self.observed = datetime.now(UTC)
        self.host = host
        # URLs of adapter and redirect hops can carry private query values.
        self.address = urlsplit(address)._replace(query="").geturl() if address else None
        self.reset = self.observed.timestamp() + remaining_s
        self.block = _pause_block(host, self.address, self.reset, self.observed)
        super().__init__(self.block.evidence)

    def describe(self, document: Document) -> Document:
        meta = {**document.meta, "host_pause_until": str(self.reset), "host_pause_host": self.host}
        if self.address:
            meta["host_pause_address"] = self.address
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
