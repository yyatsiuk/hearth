"""Optional document restrictions on an existing grant in the connected profile."""

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Literal segments only. Browsers, proxies, SPAs and servers can interpret escaped
# separators, matrix parameters, queries and fragments as a different route.
_PATH = re.compile(r"(?:/[A-Za-z0-9_~.-]+)+/?")


def _literal_path(path: str) -> bool:
    return bool(_PATH.fullmatch(path)) and not {".", ".."}.intersection(path.split("/"))


class ConnectedReadLimit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    origin: str
    path_prefixes: tuple[str, ...] | None = Field(default=None, min_length=1, max_length=100)
    automatic_reads_per_hour: int = Field(default=30, ge=0, le=1000, strict=True)

    @field_validator("origin")
    @classmethod
    def exact_origin(cls, value: str) -> str:
        # The URL normalizer imports the policy gate which imports Settings.
        from hearth.connected_browser.origins import normalize_origin  # noqa: PLC0415

        if normalize_origin(value) != value:
            raise ValueError("Use an exact canonical HTTP(S) origin without a path")
        return value

    @field_validator("path_prefixes")
    @classmethod
    def literal_prefixes(cls, values: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if values is None:
            return None
        if not all(len(path) <= 2048 and _literal_path(path) for path in values):
            raise ValueError("Use absolute paths with literal segments, such as /products")
        return tuple(dict.fromkeys(path.rstrip("/") for path in values))

    def permits(self, url: str) -> bool:
        if self.path_prefixes is None:
            return True
        parsed = urlsplit(url)
        return (
            not parsed.query
            and not parsed.fragment
            and _literal_path(parsed.path)
            and any(parsed.path == p or parsed.path.startswith(p + "/") for p in self.path_prefixes)
        )


def limit_for(limits: tuple[ConnectedReadLimit, ...], origin: str) -> ConnectedReadLimit | None:
    return next((entry for entry in limits if entry.origin == origin), None)
