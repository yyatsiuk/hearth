"""A stored HTTP response shared by the network reader and the isolated file readers."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict


class _RawMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    fetched_at: datetime


@dataclass(frozen=True, slots=True)
class RawResource:
    url: str
    final_url: str
    status: int
    headers: Mapping[str, str]
    body: bytes
    fetched_at: datetime
    # Permission is minted only from an in-flight public HTTP response, before redaction.
    # Stored captures and reconstructed resources never authorize a browser handoff.
    render_reusable: bool = False
    # For a cached workbook, the original and final addresses must cover every hop.
    redirect_count: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "headers",
            MappingProxyType(
                {
                    k.lower(): v
                    for k, v in self.headers.items()
                    if k.lower() not in {"set-cookie", "set-cookie2", "cookie", "authorization"}
                }
            ),
        )

    def save(self, prefix: Path) -> None:
        prefix.parent.mkdir(parents=True, exist_ok=True)
        prefix.with_suffix(".bin").write_bytes(self.body)
        prefix.with_suffix(".json").write_text(
            json.dumps(
                {
                    "url": self.url,
                    "final_url": self.final_url,
                    "status": self.status,
                    "headers": dict(self.headers),
                    "fetched_at": self.fetched_at.isoformat(),
                }
            )
        )

    @classmethod
    def load(cls, prefix: Path) -> RawResource:
        meta = _RawMeta.model_validate_json(prefix.with_suffix(".json").read_text())
        return cls(**meta.model_dump(), body=prefix.with_suffix(".bin").read_bytes())
