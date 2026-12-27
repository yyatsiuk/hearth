"""A stored HTTP response shared by the network reader and the isolated file readers."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict

# One Cache-Control directive: a token, with an optional token or quoted-string argument
# (RFC 9111 section 5.2). A quoted argument may hold commas and the name of another directive.
_DIRECTIVE = re.compile(r'\s*([^\s=,"]+)\s*(?:=\s*(?:"(?:[^"\\]|\\.)*"|[^,]*))?\s*(?:,|$)')


def cache_directives(value: str) -> frozenset[str]:
    """The names, lower-cased, of the directives in a Cache-Control field value."""
    return frozenset(name.lower() for name in _DIRECTIVE.findall(value))


class _RawMeta(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    final_url: str
    status: int
    headers: dict[str, str]
    fetched_at: datetime
    missing: tuple[int, int] | None = None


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
    # A PDF that had not all arrived (engine/direct/unfinished.py): the first byte that is not
    # here and the first that is again. `body` holds zeros between them; no page may use those.
    missing: tuple[int, int] | None = None
    resumes: bool = False  # hearth holds this part, and the next call asks for the rest.
    # A file from the person's own Chrome (connected_browser/files.py): never written to disk.
    private: bool = False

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

    @property
    def storable(self) -> bool:
        """Whether a cache may keep this response (RFC 9111 section 5.2.2.5).

        Only `no-store` forbids it. `private` bars shared caches, and hearth's is one person's.
        `no-cache` and `max-age=0` allow storing and ask for a check before each reuse; hearth
        answers that with its own lifetimes and `fresh` (docs/DESIGN.md section 5).
        """
        return not self.private and "no-store" not in cache_directives(
            self.headers.get("cache-control", "")
        )

    def save(self, prefix: Path, *, opener: Callable[[str, int], int] | None = None) -> None:
        if self.private:
            raise ValueError("A file from the person's Chrome is not written to disk")
        prefix.parent.mkdir(parents=True, exist_ok=True)
        with open(prefix.with_suffix(".bin"), "wb", opener=opener) as body:
            body.write(self.body)
        with open(
            prefix.with_suffix(".json"), "w", encoding="utf-8", newline="\n", opener=opener
        ) as meta:
            json.dump(
                {
                    "url": self.url,
                    "final_url": self.final_url,
                    "status": self.status,
                    "headers": dict(self.headers),
                    "fetched_at": self.fetched_at.isoformat(),
                    **({"missing": self.missing} if self.missing else {}),
                },
                meta,
            )

    @classmethod
    def load(cls, prefix: Path) -> RawResource:
        meta = _RawMeta.model_validate_json(prefix.with_suffix(".json").read_text(encoding="utf-8"))
        return cls(**meta.model_dump(), body=prefix.with_suffix(".bin").read_bytes())
