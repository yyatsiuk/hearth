"""Stable wire envelope for agent-facing replies and the installed tool catalog."""

from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from hearth.models import Frozen
from hearth.tools.sets import ToolSet


class ReplyCall(Frozen):
    cwd: str
    arguments: dict[str, Any]
    source: Literal["mcp", "cli"] = "mcp"
    tool_set: ToolSet = "all"
    json_output: bool = False
    overwrite: bool = False
    # CLI-only restrictions travel outside the installed MCP tool arguments. Omit
    # unset flags so existing clients and daemon envelopes stay compatible.
    public_only: bool = Field(default=False, exclude_if=lambda value: not value)
    no_fallback: bool = Field(default=False, exclude_if=lambda value: not value)
    allow_local: bool = Field(default=False, exclude_if=lambda value: not value)
    # The client passes pictures on. Sent only with a call that asks for them.
    takes_images: bool = Field(default=False, exclude_if=lambda value: not value)

    @field_validator("cwd")
    @classmethod
    def absolute_cwd(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("Client cwd must be absolute")
        return value

    @model_validator(mode="after")
    def cli_only(self) -> Self:
        if self.source == "mcp" and (self.json_output or self.overwrite):
            raise ValueError("JSON output and overwrite are available only through the CLI")
        if self.source == "mcp" and (self.public_only or self.no_fallback or self.allow_local):
            raise ValueError("CLI read flags require a CLI call")
        return self


class ReplyImage(Frozen):
    data: str = Field(repr=False)  # Base64.
    media_type: Literal["image/jpeg"] = "image/jpeg"


class Reply(Frozen):
    text: str
    # Preserve the CLI exit status without sending the underlying Document or report.
    failed: bool = False
    tool_error: bool = False
    catalog: str = ""
    # Left out when empty, so that a client without the field still reads every other reply.
    images: tuple[ReplyImage, ...] = Field(default=(), exclude_if=lambda value: not value)


class ToolCatalog(Frozen):
    revision: str
    tools: tuple[dict[str, Any], ...] = Field(repr=False)
