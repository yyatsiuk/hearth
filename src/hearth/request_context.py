"""Task-local job identity inherited by all of a job's outgoing requests."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

# "search" marks pages read only to order a deep search (hearth.search.deep).
Job = Literal["scrape", "batch", "crawl", "eval", "search"]
current_job: ContextVar[Job] = ContextVar("hearth_job", default="scrape")


@contextmanager
def request_scope(job: Job) -> Iterator[None]:
    token = current_job.set(job)
    try:
        yield
    finally:
        current_job.reset(token)
