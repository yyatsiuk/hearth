"""The person's own browser after a visitor check, as the fetch ladder sees it.

The daemon sets `after_check` for an ordinary single-page scrape whose caller may use the
connected browser. Batch and named evidence pages apply the same AfterCheck to finished
public results in any-site mode. The fetch ladder uses the public profile for crawl,
search glances, evidence reads, batch reads and `browser="public"`.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from hearth.models import Document, ScrapeOptions

MET_CHECK = "connected_check_fallback_met_check"


@dataclass(frozen=True, slots=True)
class SignedIn:
    """What the connected browser did with a blocked page.

    `document` is its reading (or the rate limit it met), which answers in place of the
    public result. Otherwise the public result stands, and `warning` and `step` are added
    to the reply at read time, never to the cached result.
    """

    document: Document | None = None
    warning: str = ""
    # One sentence for the result's next step, after the unlock hint; empty for none.
    step: str = ""


class AfterCheck(Protocol):
    async def __call__(
        self, url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        """None when this result and site do not qualify; behaviour is then unchanged."""
        ...


@runtime_checkable
class PreferredReader(Protocol):
    async def before_public(
        self, url: str, options: ScrapeOptions, deadline: float
    ) -> Document | None: ...


class BulkAfterCheck:
    """An opt-in for one caller-supplied page under batch pacing."""

    def __init__(self, read: AfterCheck) -> None:
        self.read = read
        self.in_ladder = False

    async def __call__(
        self, url: str, options: ScrapeOptions, public: Document, deadline: float
    ) -> SignedIn | None:
        return await self.read(url, options, public, deadline)


after_check: ContextVar[AfterCheck | None] = ContextVar("hearth_after_check", default=None)


@contextmanager
def signed_in_scope(read: AfterCheck | None) -> Iterator[None]:
    token = after_check.set(read)
    try:
        yield
    finally:
        after_check.reset(token)


def noted(document: Document, note: SignedIn | None) -> Document:
    """The public result with the connected browser's note, for this reply only."""
    if note is None or not note.warning:
        return document
    update: dict[str, object] = {
        "diagnostics": document.diagnostics.model_copy(
            update={"warnings": (*document.diagnostics.warnings, note.warning)}
        )
    }
    if note.step and not document.ok and document.block is not None:
        suggestion = f"{document.block.suggestion} {note.step}".strip()
        update["block"] = document.block.model_copy(update={"suggestion": suggestion})
    return document.model_copy(update=update)
