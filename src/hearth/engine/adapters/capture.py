"""An adapter capture retains the inputs, so offline runs exercise today's parsers."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from hearth.data_output import named_value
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
from hearth.engine.documents import stats
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.read_focus import current_focus


class _Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    url: str
    count: int = Field(ge=0, le=1000)

    @field_validator("count")
    @classmethod
    def _resource_count(cls, value: int, info: ValidationInfo) -> int:
        if info.data.get("name") in {"research_timeout", "research_unavailable"}:
            return value
        if (value == 0) != (
            info.data.get("name")
            in {
                "research_ondemand",
                "official_poll_wait",
                "official_bls_quota",
                "official_bls_unavailable",
                "official_ep_quota",
            }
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

    def parse(self, options: ScrapeOptions) -> Document:
        doc = self._summary(options)
        if not doc.ok:
            return doc
        # Only the record at the requested URL can answer for itself. An adapter may
        # also have fetched metadata, related records or a different representation.
        for raw in self.resources:
            if (
                raw.url != self.url
                or raw.status != 200
                or not raw.body[:256].lstrip().startswith(b"{")
            ):
                continue
            focus = current_focus.get()
            if focus and (value := named_value(raw.body, focus.query, focus.limit)):
                return doc.model_copy(
                    update={
                        "markdown": value,
                        "stats": stats(value),
                        "meta": {**doc.meta, "focused_read": "true"},
                    }
                )
            return doc.model_copy(update={"meta": {**doc.meta, "native_record": "true"}})
        return doc

    def _summary(self, options: ScrapeOptions) -> Document:  # noqa: PLR0911, PLR0912 - capture format dispatch
        if self.name == "research_ondemand":
            return Document(
                url=self.url,
                final_url=self.url,
                tier="adapter",
                status="error",
                error="This publisher offers individual record lookups. Use scrape for this URL.",
                fetched_at=datetime.now(UTC),
            )
        # Older captures serialized endpoint failures. Live reads leave them to the router.
        if self.name in {"research_timeout", "research_unavailable"}:
            last = self.resources[-1] if self.resources else None
            status = last.status if last and last.status != 200 else None
            if last and status in {403, 429}:
                return official.refusal(self.url, last, contact=False)
            timed_out = self.name == "research_timeout"
            return Document(
                url=self.url,
                final_url=self.url,
                tier="adapter",
                block=(
                    BlockInfo(
                        kind="timeout",
                        evidence="Publisher API timed out.",
                        suggestion="Retry this URL separately.",
                    )
                    if timed_out
                    else None
                ),
                status="not_found" if status in {404, 410} else "error",
                http_status=status,
                error="Publisher API timed out."
                if timed_out
                else "The publisher API could not supply this record.",
                fetched_at=last.fetched_at if last else datetime.now(UTC),
            )
        if self.name in {"official_bls_quota", "official_bls_unavailable"}:
            return official.bls_failure(self.url, quota=self.name == "official_bls_quota")
        if self.name in {"official_poll_wait", "official_ep_quota"}:
            return Document(
                url=self.url,
                final_url=self.url,
                tier="adapter",
                status="error",
                content_type="adapter",
                error=(
                    "The local EPO weekly download allowance is unavailable. Try later."
                    if self.name == "official_ep_quota"
                    else "NWS alert polling is limited to one request every 30 seconds. "
                    "Retry later."
                ),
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
        parsers = {
            "npm_record": registries.npm_record,
            "pypi_record": registries.pypi_record,
            "npm": registries.parse_npm,
            "arxiv": arxiv.parse,
            "huggingface": huggingface.parse,
        }
        if parser := parsers.get(self.name):
            return parser(self.url, self.resources, options)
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
