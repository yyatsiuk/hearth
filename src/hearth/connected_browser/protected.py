"""Owner-selected exceptions to the curated protected-host rules."""

import re
import tomllib
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator


@cache
def rules() -> tuple[frozenset[str], frozenset[str]]:
    data = tomllib.loads(Path(__file__).with_name("protected.toml").read_text(encoding="utf-8"))
    labels = frozenset(data.pop("portal_labels"))
    return frozenset(host for group in data.values() for host in group), labels


def _matches(host: str, domains: frozenset[str] | tuple[str, ...]) -> bool:
    return any(host == domain or host.endswith("." + domain) for domain in domains)


class AnySiteSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    enabled: bool = Field(default=False, strict=True)
    protect_builtin: bool = Field(default=True, strict=True)
    also_protect: tuple[str, ...] = Field(default=(), max_length=500)
    allow_protected: tuple[str, ...] = Field(default=(), max_length=500)
    per_origin_per_hour: int = Field(default=30, ge=0, le=1000, strict=True)
    total_per_hour: int = Field(default=60, ge=0, le=1000, strict=True)

    @field_validator("also_protect", "allow_protected")
    @classmethod
    def hostnames(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        names = tuple(value.lower().removesuffix(".") for value in values)
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        if any(
            len(name) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*", name) for name in names
        ):
            raise ValueError("Use a hostname without a scheme, port, wildcard or path")
        return tuple(dict.fromkeys(names))

    def protected(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        if _matches(host, self.also_protect):
            return True
        if not self.protect_builtin or host in self.allow_protected:
            return False
        domains, labels = rules()
        return _matches(host, domains) or bool(labels.intersection(host.split(".")))

    def rule_count(self) -> int:
        domains, labels = rules() if self.protect_builtin else (frozenset(), frozenset())
        return len(domains.union(self.also_protect)) + len(labels)
