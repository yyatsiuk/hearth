"""Task-local job identity inherited by all of a job's outgoing requests."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

Job = Literal["scrape", "batch", "crawl", "eval"]
current_job: ContextVar[Job] = ContextVar("hearth_job", default="scrape")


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


# True for a read that needs only what a page shows once it is still: the pages a deep
# search reads to order its results. Such a read skips the scroll pass, does not wait out a
# challenge, and is not written to the page cache (engine/settle.py, engine/router.py).
glancing: ContextVar[bool] = ContextVar("hearth_glancing", default=False)


@contextmanager
def glance() -> Iterator[None]:
    token = glancing.set(True)
    try:
        yield
    finally:
        glancing.reset(token)
