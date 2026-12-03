"""Validated wire requests shared by CLI, MCP and daemon."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, field_validator, model_validator

from hearth.changes.models import Target
from hearth.config import Settings
from hearth.engine.urls import with_https
from hearth.models import (
    BrowserChoice,
    CrawlOptions,
    Document,
    Frozen,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
)
from hearth.policy_files import PolicyIdentity

_validation_settings: ContextVar[Settings | None] = ContextVar("validation_settings", default=None)


@contextmanager
def validation_settings(settings: Settings) -> Iterator[None]:
    """Use the daemon's loaded settings during synchronous wire-model validation."""
    token = _validation_settings.set(settings)
    try:
        yield
    finally:
        _validation_settings.reset(token)


class ClientRequest(Frozen):
    cwd: str = Field(min_length=1)
    source: Literal["cli", "mcp"] = "cli"

    @model_validator(mode="after")
    def safe_mcp_output(self) -> Self:
        if self.source != "mcp":
            return self
        if getattr(self, "overwrite", False):
            from hearth.output import OutputPathError  # noqa: PLC0415

            raise OutputPathError("Overwrite is available only through the CLI")
        for field in ("save_to", "out_dir"):
            value = getattr(self, field, None)
            if value is None:
                continue
            from hearth.output import allowed_roots, preflight_mcp_output  # noqa: PLC0415

            settings = _validation_settings.get()
            allowed = allowed_roots(self.cwd, settings if settings is not None else Settings())
            preflight_mcp_output(
                self.cwd,
                value,
                allowed,
                directory=field == "out_dir",
                rows=isinstance(self, ScrapeRequest),
            )
        return self

    @field_validator("cwd")
    @classmethod
    def absolute_cwd(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("Client cwd must be absolute")
        return value


_WebAddress = Annotated[str, AfterValidator(with_https)]
_ReadURL = Annotated[_WebAddress, Field(min_length=1, max_length=8192)]


class ScrapeRequest(ClientRequest):
    url: _ReadURL
    browser: BrowserChoice = "public"
    options: ScrapeOptions = ScrapeOptions()
    save_to: str | None = None
    # With save_to, only this section (number or title from the outline) is written.
    section: str | None = Field(default=None, max_length=500)
    overwrite: bool = False


class BatchRequest(ClientRequest):
    urls: tuple[_WebAddress, ...] = Field(min_length=1, max_length=100)
    options: ScrapeOptions = ScrapeOptions()
    out_dir: str | None = None
    overwrite: bool = False


class BatchRowRequest(BatchRequest):
    """Installed tool inputs for the read tasks. The raw batch wire stays unchanged."""

    query: str | None = None
    max_chars_each: int = Field(ge=1)


class SearchRequest(ClientRequest):
    query: str = Field(min_length=1, max_length=4096)
    options: SearchOptions = SearchOptions()
    fresh: bool = False


class BatchSearchRequest(ClientRequest):
    queries: tuple[Annotated[str, Field(min_length=1, max_length=4096)], ...] = Field(
        min_length=1, max_length=10
    )
    options: SearchOptions = SearchOptions()

    @field_validator("queries")
    @classmethod
    def nonblank_queries(cls, queries: tuple[str, ...]) -> tuple[str, ...]:
        if any(not query.strip() for query in queries):
            raise ValueError("Search queries cannot be blank")
        return queries


class MapRequest(ClientRequest):
    url: _ReadURL
    search: str | None = None
    limit: int = Field(default=500, ge=1, le=50_000)


class CrawlRequest(ClientRequest):
    url: _ReadURL
    out_dir: str = Field(min_length=1)
    options: CrawlOptions = CrawlOptions()
    overwrite: bool = False


class ChangesRequest(ClientRequest):
    """`changes`: a new endpoint with its own models; no existing model gained a field."""

    target: Target
    since: date
    # Old typed clients forbid extra release fields; the detailed tool opts in.
    changelogs: bool = Field(default=False, exclude_if=lambda value: not value)


class EvidenceReadRequest(ClientRequest):
    """`/v1/evidence-read`: an `evidence` call's page reads, one deadline for all of them.

    A new endpoint with its own models (2026-11-19); a client started before it composes
    the call from `/v1/search` and one-page `/v1/batch` reads, which are unchanged.
    """

    # The results in rank order; the first `pages` distinct pages are read, and the next
    # result takes the slot of one that turns out to be another result's page.
    urls: tuple[_ReadURL, ...] = Field(min_length=1, max_length=10)
    pages: int = Field(default=5, ge=1, le=5)
    # Wall clock from when the daemon received the call, queue time included.
    wait_s: float = Field(default=6, ge=1, le=30)
    # The pages are the caller's own (`evidence(urls=…)`, 2026-11-26): the time a page waits
    # in hearth's own queues does not count against `wait_s`, up to
    # `read_window.NAMED_PACING_S` for each named page of its host. Without it, as before.
    named: bool = False


# Sent by a client that quotes every reading of an evidence call, past the first `pages` too
# (2026-11-19). A call without it reads the first `pages` only, as before: a client from
# before spare reads renders five readings and would lose a page given up for a spare.
SPARES_HEADER = "X-Hearth-Evidence-Spares"
# Sent by a client that accepts a reply once the call holds `[evidence_enough] readings`
# readings and its first results have ended (2026-11-20). A call without it returns at
# `pages` readings, as before.
ENOUGH_HEADER = "X-Hearth-Evidence-Enough"


class EvidencePage(Frozen):
    url: str
    # None: a copy of another result's page (`copy_of`, its index), or not read.
    document: Document | None = None
    copy_of: int | None = None
    # When its reading was in hand, from the start of the call.
    read_ms: int | None = None


class EvidenceRead(Frozen):
    pages: tuple[EvidencePage, ...]
    elapsed_ms: int


class EvidenceRequest(ClientRequest):
    """`/v1/evidence`: an `evidence` call's search and its page reads in one request.

    A new endpoint with its own models (2026-11-20): reads may begin before the search is
    complete. A client meeting a daemon without it composes the call from `/v1/search` and
    `/v1/evidence-read`, which are unchanged.
    """

    query: str = Field(min_length=1, max_length=4096)
    options: SearchOptions = SearchOptions()
    pages: int = Field(default=5, ge=1, le=5)
    # Shared post-search budget, including time reserved for the reply.
    wait_s: float = Field(default=6, ge=1, le=30)
    # The caller left `wait_s` at its default (2026-11-26): the reads may wait up to
    # `[evidence_extend] extra_s` past it for the first results still coming. Without it
    # `wait_s` is a hard limit, as before.
    extend: bool = False


class EvidenceAnswer(Frozen):
    # The search as `/v1/search` answers it.
    search: SearchResponse
    # Its first ten distinct results (result_copies.collapse), in order, and their reads.
    pages: tuple[EvidencePage, ...]
    search_ms: int
    elapsed_ms: int


class Health(Frozen):
    version: str
    build_id: str
    pid: int
    policy_identity: tuple[PolicyIdentity, ...] = ()
    policy_hash: str = ""
    policy_rules: tuple[int, ...] = ()
    policy_error: str | None = None
