"""Validated wire requests shared by CLI, MCP and daemon."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from hearth.changes.models import Target
from hearth.config import Settings
from hearth.models import (
    BrowserChoice,
    CrawlOptions,
    Document,
    Frozen,
    ScrapeOptions,
    SearchOptions,
    SearchResponse,
)
from hearth.output import OutputPathError, allowed_roots, preflight_output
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
            raise OutputPathError("Overwrite is available only through the CLI")
        for field in ("save_to", "out_dir"):
            value = getattr(self, field, None)
            if value is None:
                continue
            path = Path(self.cwd) / Path(value).expanduser()
            settings = _validation_settings.get()
            allowed = allowed_roots(self.cwd, settings if settings is not None else Settings())
            for candidate in (path, path.resolve()):
                roots = tuple(
                    variant
                    for root in allowed
                    for variant in (root.expanduser().absolute(), root.expanduser().resolve())
                    if candidate.is_relative_to(variant)
                )
                if not roots:
                    raise OutputPathError("Output path is outside every allowed root")
                # A project may itself live below .worktrees; only its output is inspected.
                root = max(roots, key=lambda matched: len(matched.parts))
                if any(
                    part.startswith(".") and part not in (".", "..")
                    for part in candidate.relative_to(root).parts
                ):
                    raise OutputPathError("MCP output paths cannot contain hidden components")
                if field == "save_to" and candidate.suffix.lower() not in {
                    ".md",
                    ".markdown",
                    ".txt",
                    ".json",
                }:
                    raise OutputPathError(
                        "MCP output requires a document extension: .md, .markdown, .txt, .json"
                    )
            preflight_output(path, allowed, directory=field == "out_dir")
        return self

    @field_validator("cwd")
    @classmethod
    def absolute_cwd(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("Client cwd must be absolute")
        return value


class ScrapeRequest(ClientRequest):
    url: str = Field(min_length=1, max_length=8192)
    browser: BrowserChoice = "public"
    options: ScrapeOptions = ScrapeOptions()
    save_to: str | None = None
    # With save_to, only this section (number or title from the outline) is written.
    section: str | None = Field(default=None, max_length=500)
    overwrite: bool = False


class BatchRequest(ClientRequest):
    urls: tuple[str, ...] = Field(min_length=1, max_length=100)
    options: ScrapeOptions = ScrapeOptions()
    out_dir: str | None = None
    overwrite: bool = False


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
    url: str = Field(min_length=1, max_length=8192)
    search: str | None = None
    limit: int = Field(default=500, ge=1, le=50_000)


class CrawlRequest(ClientRequest):
    url: str = Field(min_length=1, max_length=8192)
    out_dir: str = Field(min_length=1)
    options: CrawlOptions = CrawlOptions()
    overwrite: bool = False


class ChangesRequest(ClientRequest):
    """`changes`: a new endpoint with its own models; no existing model gained a field."""

    target: Target
    since: date


class EvidenceReadRequest(ClientRequest):
    """`/v1/evidence-read`: an `evidence` call's page reads, one deadline for all of them.

    A new endpoint with its own models (2026-11-19); a client started before it composes
    the call from `/v1/search` and one-page `/v1/batch` reads, which are unchanged.
    """

    # The results in rank order; the first `pages` distinct pages are read, and the next
    # result takes the slot of one that turns out to be another result's page.
    urls: tuple[Annotated[str, Field(min_length=1, max_length=8192)], ...] = Field(
        min_length=1, max_length=10
    )
    pages: int = Field(default=5, ge=1, le=5)
    # Wall clock from when the daemon received the call, queue time included.
    wait_s: float = Field(default=6, ge=1, le=30)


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
    # The reads end this long after the search ended, as for `/v1/evidence-read`.
    wait_s: float = Field(default=6, ge=1, le=30)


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
