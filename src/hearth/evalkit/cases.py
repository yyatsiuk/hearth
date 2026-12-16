"""Strict case-file contracts. The maintainer owns the eval needles."""

import hashlib
import json
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import Field, HttpUrl, TypeAdapter, model_validator

from hearth.models import Frozen, Status

Category = Literal[
    "docs",
    "article",
    "forum",
    "code",
    "paper",
    "pdf",
    "text",
    "spa",
    "table",
    "product",
    "math",
    "news",
    "i18n",
    "long",
    "protected",
    "wall",
    "error",
]


class Structure(Frozen):
    min_headings: int = Field(default=0, ge=0)
    min_code_blocks: int = Field(default=0, ge=0)
    min_tables: int = Field(default=0, ge=0)
    links: tuple[str, ...] = ()


class Case(Frozen):
    id: str = Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")
    url: str
    category: Category
    expect: Status
    needles: tuple[str, ...] = ()
    anti_needles: tuple[str, ...] = ()
    structure: Structure = Structure()
    block_kind: str | None = None
    notes: str | None = None
    aside_is_content: bool = False

    @model_validator(mode="after")
    def validate_case(self) -> Self:
        TypeAdapter(HttpUrl).validate_python(self.url)
        if not self.id.startswith(self.category + "-"):
            raise ValueError("Case id must start with its category")
        if self.expect == "ok" and not self.needles:
            raise ValueError("An ok case must specify needles")
        if any(not needle.strip() for needle in (*self.needles, *self.anti_needles)):
            raise ValueError("Needles must not be empty")
        return self

    @property
    def fingerprint(self) -> str:
        data = self.model_dump(exclude={"notes", "aside_is_content"})
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def load_cases(directory: Path = Path("evals/cases")) -> tuple[Case, ...]:
    result: list[Case] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.yaml")):
        for case in TypeAdapter(tuple[Case, ...]).validate_python(
            yaml.safe_load(path.read_text(encoding="utf-8"))
        ):
            if case.id in seen:
                raise ValueError(f"Duplicate case id: {case.id}")
            seen.add(case.id)
            result.append(case)
    if not result:
        raise ValueError(f"No eval cases found under {directory}")
    return tuple(result)


def select(
    cases: tuple[Case, ...], only: tuple[str, ...] = (), category: str | None = None
) -> tuple[Case, ...]:
    unknown = set(only) - {case.id for case in cases}
    if unknown:
        raise ValueError("Unknown eval ids: " + ", ".join(sorted(unknown)))
    selected = tuple(
        c
        for c in cases
        if (not only or c.id in only) and (category is None or c.category == category)
    )
    if not selected:
        raise ValueError("No cases match the selection")
    return selected
