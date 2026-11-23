"""An adapter capture retains the inputs, so offline runs exercise today's parsers."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from hearth.engine.adapters import (
    arxiv,
    github,
    hackernews,
    huggingface,
    official,
    reddit,
    registries,
    stackexchange,
)
from hearth.engine.direct import RawResource
from hearth.models import Document, ScrapeOptions


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    url: str
    count: int = Field(ge=0, le=1000)

    @field_validator("count")
    @classmethod
    def _resource_count(cls, value: int, info: ValidationInfo) -> int:
        if (value == 0) != (
            info.data.get("name")
            in {"official_poll_wait", "official_bls_quota", "official_bls_unavailable"}
        ):
            raise ValueError("Only a locally deferred request has zero resources")
        return value


@dataclass(frozen=True, slots=True)
class AdapterCapture:
    name: str
    url: str
    resources: tuple[RawResource, ...]

    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        manifest = _Manifest(name=self.name, url=self.url, count=len(self.resources))
        (directory / "manifest.json").write_text(manifest.model_dump_json())
        for index, resource in enumerate(self.resources):
            resource.save(directory / str(index))

    @classmethod
    def load(cls, directory: Path) -> "AdapterCapture":
        manifest = _Manifest.model_validate_json((directory / "manifest.json").read_text())
        return cls(
            manifest.name,
            manifest.url,
            tuple(RawResource.load(directory / str(i)) for i in range(manifest.count)),
        )

    def parse(self, options: ScrapeOptions) -> Document:  # noqa: PLR0911 - parser dispatch
        if self.name in {"official_bls_quota", "official_bls_unavailable"}:
            return official.bls_failure(self.url, quota=self.name == "official_bls_quota")
        if self.name == "official_poll_wait":
            return Document(
                url=self.url,
                final_url=self.url,
                tier="adapter",
                status="error",
                content_type="adapter",
                error="NWS alert polling is limited to one request every 30 seconds. Retry later.",
                fetched_at=datetime.now(UTC),
            )
        if self.name in {"official_contact", "official_limited"}:
            return official.refusal(
                self.url, self.resources[-1], contact=self.name == "official_contact"
            )
        if self.name == "official":
            return official.parse(self.url, self.resources, options)
        if self.name == "github_blob":
            return github.parse_blob(self.url, self.resources[0].body, options)
        if self.name == "npm":
            return registries.parse_npm(self.url, self.resources, options)
        if self.name == "arxiv":
            return arxiv.parse(self.url, self.resources, options)
        if self.name == "huggingface":
            return huggingface.parse(self.url, self.resources, options)
        payloads = tuple(json.loads(resource.body) for resource in self.resources)
        if self.name == "hackernews":
            return hackernews.parse(self.url, payloads[0], options)
        if self.name == "reddit":
            extra = tuple(t for p in payloads[1:] for t in p["json"]["data"]["things"])
            return reddit.parse(self.url, payloads[0], extra, options)
        if self.name == "stackexchange":
            return stackexchange.parse(self.url, payloads, options)
        if self.name == "github_thread":
            return github.parse_thread(self.url, payloads, options)
        if self.name == "github_readme":
            return github.parse_readme(self.url, payloads[0], options)
        if self.name in {"npm", "pypi"}:
            return registries.parse(self.url, self.name, payloads[0], options)
        raise ValueError(f"Unknown adapter capture kind: {self.name}")
