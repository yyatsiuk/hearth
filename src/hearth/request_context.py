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
