"""How a rate limit or a proxy's own 407 reads as coverage (one rule for every source reader).

A 429, or a page that named a wait, is the publisher asking readers to slow down: the person
waits, they do not open the page by hand. A 407 is hearth's own egress proxy asking for
credentials, which the publisher never sent: it is a setup problem, never a refusal.
"""

from typing import Literal, NamedTuple

from hearth.models import Document

WAIT_ACTION = "Wait, then read this public page again."
PROXY_REASON = (
    "Hearth's own proxy asked for credentials (HTTP 407). "
    "Check the egress proxy settings; the publisher did not refuse this read."
)
_WAIT_KINDS = frozenset({"rate_limited", "http_429"})


class LimitNote(NamedTuple):
    status: Literal["refused", "error"]
    reason: str
    action: str | None


def rate_limited(doc: Document) -> bool:
    """The read ended on a 429, or on a page the engine classed as asking for a wait."""
    return doc.http_status == 429 or (doc.block is not None and doc.block.kind in _WAIT_KINDS)


def limit_note(doc: Document) -> LimitNote | None:
    """The coverage wording for a rate limit or a 407; None for any other read.

    A rate limit keeps the `refused` status so a call stops asking that host, but it says
    "wait" and never "open this page in your browser".
    """
    if doc.http_status == 407:
        return LimitNote("error", PROXY_REASON, None)
    if rate_limited(doc):
        code = f" (HTTP {doc.http_status})" if doc.http_status else ""
        return LimitNote("refused", f"The publisher is rate limiting reads{code}.", WAIT_ACTION)
    return None
