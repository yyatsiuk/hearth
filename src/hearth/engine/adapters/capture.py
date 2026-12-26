"""An adapter capture retains the inputs, so offline runs exercise today's parsers."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from hearth.engine.adapters import (
    arxiv,
    github,
    hackernews,
    huggingface,
    ncbi,
    official,
    official_output,
    official_register,
    pubchem,
    reddit,
    registries,
    rxiv,
    stackexchange,
)
from hearth.engine.adapters.official_view import SUMMARY_CHARS, record_view
from hearth.engine.adapters.release_fields import release_field_answer, release_values
from hearth.engine.direct.client import RawResource
from hearth.engine.document.assemble import stats
from hearth.models import BlockInfo, Document, ScrapeOptions
from hearth.reading.focus import current_focus
from hearth.structured.fields import named_fields, named_value

if TYPE_CHECKING:
    from hearth.engine.adapters.fetch import FetchContext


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


@dataclass(frozen=True)
class AdapterCapture:
    name: str
    url: str
    resources: tuple[RawResource, ...]

    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        manifest = _Manifest(name=self.name, url=self.url, count=len(self.resources))
        (directory / "manifest.json").write_text(
            manifest.model_dump_json(), encoding="utf-8", newline="\n"
        )
        for index, resource in enumerate(self.resources):
            resource.save(directory / str(index))

    @classmethod
    def load(cls, directory: Path) -> AdapterCapture:
        manifest = _Manifest.model_validate_json(
            (directory / "manifest.json").read_text(encoding="utf-8")
        )
        return cls(
            manifest.name,
            manifest.url,
            tuple(RawResource.load(directory / str(i)) for i in range(manifest.count)),
        )

    async def read(
        self, ctx: FetchContext, options: ScrapeOptions
    ) -> tuple[Document, AdapterCapture]:
        # Leave enough time to render a useful record if parsing its companion runs long.
        capture = self
        if (
            self.name == "official"
            and len(self.resources) == 2
            and official_register.matches(self.url)
        ):
            try:
                async with ctx.companion_budget(float("inf"), reserve_s=0.2):
                    return await asyncio.to_thread(self.parse, options, project=False), self
            except TimeoutError:
                logging.getLogger(__name__).info("Federal Register full text exceeded parse budget")
                capture = replace(self, resources=self.resources[:1])
        try:
            return await asyncio.to_thread(capture.parse, options, project=False), capture
        except rxiv.UnverifiedPage:
            # A 200 landing page may describe another version. Save the publisher's
            # revision list as well so offline replay makes the same identity check.
            item = rxiv.record(capture.url)
            assert item is not None
            details = await ctx.fetch(item.details)
            capture = replace(capture, resources=(*capture.resources, details))
            return await asyncio.to_thread(capture.parse, options, project=False), capture

    @cached_property
    def native_body(self) -> bytes | None:
        # Match the requested record or a registry's project alias, never a companion.
        address = registries.record_address(self.url) or self.url
        for raw in self.resources:
            if (
                raw.url == address
                and raw.status == 200
                and raw.body[:256].lstrip().startswith(b"{")
            ):
                if self.name in {"pypi", "pypi_record"} and urlsplit(self.url).path.startswith(
                    "/project/"
                ):
                    # Older releases would add tens of MB to a project page cache row.
                    payload = json.loads(raw.body)
                    current = {key: value for key, value in payload.items() if key != "releases"}
                    return json.dumps(current, separators=(",", ":")).encode()
                return raw.body
        return None

    def parse(self, options: ScrapeOptions, *, project: bool = True) -> Document:
        doc = self._summary(options)
        if doc.ok and (body := self.native_body) is not None:
            doc = doc.model_copy(update={"meta": {**doc.meta, "native_record": "true"}})
            return native_view(doc, body) if project else doc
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
                return official_output.refusal(self.url, last, contact=False)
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
            return official_output.bls_failure(self.url, quota=self.name == "official_bls_quota")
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
            return official_output.refusal(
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
            "rxiv": rxiv.parse,
            "huggingface": huggingface.parse,
            "ncbi": ncbi.parse,
            "pubchem": pubchem.parse,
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


def native_view(doc: Document, body: bytes) -> Document:
    focus = current_focus.get()
    view = record_view(doc)
    if focus and "release_version" in doc.meta:
        # Named release fields precede values for individual files or previous releases.
        if release_field_answer(doc, focus.query):
            return doc
        if value := release_values(doc, body, focus.query, focus.limit):
            return _focused_document(doc, value)
        if urlsplit(doc.url).path.startswith("/project/"):
            # Project page prose stays searchable; explicit manifest paths retain their meaning.
            if ("." in focus.query or "[" in focus.query) and (
                value := named_value(body, focus.query, focus.limit)
            ):
                return _focused_document(doc, value)
            return doc

    if focus and not (view and view.identifier(focus.query)):
        room = focus.limit - (len(view.reference) + 2 if view else 0)
        if room > 0 and (
            value := named_value(body, focus.query, room)
            or named_fields(body, focus.query, room, doc.fetched_at)
        ):
            return _focused_document(doc, value)
    return doc


def _focused_document(doc: Document, value: str) -> Document:
    meta = {**doc.meta, "focused_read": "true"}
    if view := record_view(doc):
        value = view.reference + "\n\n" + value
        meta[SUMMARY_CHARS] = str(len(value))
    return doc.model_copy(update={"markdown": value, "stats": stats(value), "meta": meta})
