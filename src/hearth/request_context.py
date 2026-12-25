"""Task-local job identity inherited by all of a job's outgoing requests."""

from asyncio import Event, Future
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from typing import Any, Literal, Protocol

Job = Literal["scrape", "batch", "crawl", "eval"]
current_job: ContextVar[Job] = ContextVar("hearth_job", default="scrape")

# The agent session a read belongs to, for the pages held open for it (cache/open_pages.py):
# the MCP server's process id. None for the CLI, where each command is its own process, and
# where a connection does not name its process (Windows): nothing is held for those.
client_session: ContextVar[int | None] = ContextVar("hearth_client_session", default=None)


@contextmanager
def client_scope(session: int | None) -> Iterator[None]:
    token = client_session.set(session)
    try:
        yield
    finally:
        client_session.reset(token)


@contextmanager
def request_scope(job: Job) -> Iterator[None]:
    token = current_job.set(job)
    try:
        yield
    finally:
        current_job.reset(token)


# Public copies must not send a second request back to a host that refused identified HTTP.
copy_excluded_hosts: ContextVar[frozenset[str]] = ContextVar(
    "hearth_copy_excluded_hosts", default=frozenset()
)


@contextmanager
def copy_host_scope(hosts: frozenset[str]) -> Iterator[None]:
    token = copy_excluded_hosts.set(hosts)
    try:
        yield
    finally:
        copy_excluded_hosts.reset(token)


# False for a read that must be the live page or nothing: the pages a deep search reads to
# order its results. Not a job kind: routing has one route per job and no other meaning.
copies_allowed: ContextVar[bool] = ContextVar("hearth_copies_allowed", default=True)


@contextmanager
def live_only() -> Iterator[None]:
    """Reads started inside take no archived or open copy (engine/recovery)."""
    token = copies_allowed.set(False)
    try:
        yield
    finally:
        copies_allowed.reset(token)


# True while Chrome renders an archive's stored copy of a page: it loads what can bring text and
# leaves out the rest (engine/browser/fetch.py).
text_only: ContextVar[bool] = ContextVar("hearth_text_only", default=False)


@contextmanager
def text_only_scope(wanted: bool) -> Iterator[None]:
    token = text_only.set(wanted)
    try:
        yield
    finally:
        text_only.reset(token)


class CopyWait(Protocol):
    """A multi-page read that may stop waiting for the copy of a missing or refused page."""

    def searching(self) -> AbstractContextManager[Event]:
        """Around one page's search; the event is set once only such searches are left."""
        ...


copy_wait: ContextVar[CopyWait | None] = ContextVar("hearth_copy_wait", default=None)


# A car read gets one original, anonymous attempt. Only genuine HTTP redirects to
# supported forms on the same publisher are eligible to continue that navigation.
original_redirect: ContextVar[Callable[[str], bool] | None] = ContextVar(
    "hearth_original_redirect", default=None
)
# 407 is not here: it is hearth's own proxy asking for credentials, never the publisher's refusal.
PUBLIC_REFUSALS = frozenset({401, 403, 405, 406, 429, 451})
# A JSON feed a topic asks for by name may be larger than an ordinary page's text cap; an
# employer's whole posting board is one such feed (jobs/reader.py states the measurement).
FEED_CAP_LIMIT = 24 * 1024 * 1024
feed_cap: ContextVar[int | None] = ContextVar("hearth_feed_cap", default=None)


@contextmanager
def larger_feed(max_bytes: int) -> Iterator[None]:
    """JSON bodies read inside may be up to `max_bytes` (at most 24 MB); other kinds unchanged."""
    token = feed_cap.set(min(max_bytes, FEED_CAP_LIMIT))
    try:
        yield
    finally:
        feed_cap.reset(token)


@contextmanager
def original_public(redirect_allowed: Callable[[str], bool]) -> Iterator[None]:
    token = original_redirect.set(redirect_allowed)
    try:
        with live_only():
            yield
    finally:
        original_redirect.reset(token)


# True for a read that needs only what a page shows once it is still: the pages a deep
# search reads to order its results. Such a read skips the scroll pass, does not wait out a
# challenge, and is not written to the page cache (engine/browser/settle.py, engine/router.py).
glancing: ContextVar[bool] = ContextVar("hearth_glancing", default=False)

# Only the non-deep time filter needs dates without the rest of the rendered page.
checking_page_date: ContextVar[bool] = ContextVar("hearth_checking_page_date", default=False)


@contextmanager
def glance() -> Iterator[None]:
    token = glancing.set(True)
    try:
        yield
    finally:
        glancing.reset(token)


# True for a request that starts before others queued for the same host: an evidence call's
# plain request, asked beside renders of the same host that each hold one of its slots for
# seconds (engine/http_first/stand_in.py). The host's limits and spacing still apply.
urgent: ContextVar[bool] = ContextVar("hearth_urgent", default=False)
# True for a request no caller waits for: the plain request beside a slow browser read, and what
# is compared behind a reply. It waits its turn and never ends a page that is still finishing
# behind an early answer (engine/ladder/finishing_reads.py).
optional: ContextVar[bool] = ContextVar("hearth_optional", default=False)

# Given by an evidence call's plain request: set once the host's queue lets the request go, so
# that the wait before Chrome starts leaves queue time out (engine/http_first/stand_in.py).
plain_sent: ContextVar[Event | None] = ContextVar("hearth_plain_sent", default=None)


class StandIn(Protocol):
    """One page of an `evidence` call's reads (read_set.py), as the page's read sees it.

    The page is asked over plain HTTP at once, and its glance render starts if that request
    may not answer. A plain reading that passed the checks is offered; it answers for the
    page at once when no render was started, else when the preference window has passed and
    the render is not back (`needed`).
    """

    @property
    def deadline(self) -> float:
        """The call's end on the event loop's clock; the page's reads end with it."""
        ...

    def offer(self, final_url: str) -> None:
        """A passing plain reading of the page is in hand; it landed on `final_url`."""

    def declined(self) -> None:
        """No passing plain reading will come: the plain request ended without one, or the
        page is not asked over plain HTTP."""

    async def needed(self) -> None:
        """Returns when a passing plain reading may stand in for the render."""

    def track(self, work: Future[Any]) -> None:
        """Work of this page given up and still ending (a render closing its page)."""


# Set for each page read of one `evidence` call (read_set.py) or undated deep search
# (search/deep.py); None for every other read.
standing_in: ContextVar[StandIn | None] = ContextVar("hearth_standing_in", default=None)


class HostPlace(Protocol):
    """One page of an `evidence` call (read_set.py), as a host's queues see its requests.

    Requests of one call that wait for the same host go in the order of their keys, lowest
    first (host_order.py); requests of other work are ordered as before.
    """

    @property
    def call(self) -> object:
        """The call; keys compare only within it."""
        ...

    def key(self, *, urgent: bool) -> tuple[int, ...]:
        """The request's place; `urgent` for the page's plain request."""
        ...

    def watch(self, wake: Callable[[], None]) -> Callable[[], None]:
        """Call `wake` whenever the key may have changed; returns the call that stops it."""
        ...

    def rendering(self) -> "HostPlace":
        """The same page as its render's requests see it (egress/browser.py)."""
        ...


# Set for each page read of one `evidence` call (read_set.py); None for every other read.
host_place: ContextVar[HostPlace | None] = ContextVar("hearth_host_place", default=None)


# Only a SiteReader request for robots.txt or a sitemap may claim this pacing.
discovery_file: ContextVar[bool] = ContextVar("hearth_discovery_file", default=False)

# A map can start discovery for the landed page while Chrome still settles and scrolls it.
map_landing: ContextVar[Callable[[str, str], None] | None] = ContextVar(
    "hearth_map_landing", default=None
)
