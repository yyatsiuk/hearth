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
from hearth.models import BrowserChoice, CrawlOptions, Frozen, ScrapeOptions, SearchOptions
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


class Health(Frozen):
    version: str
    build_id: str
    pid: int
    policy_identity: tuple[PolicyIdentity, ...] = ()
    policy_hash: str = ""
    policy_rules: tuple[int, ...] = ()
    policy_error: str | None = None
