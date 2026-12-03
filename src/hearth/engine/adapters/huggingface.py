"""Hugging Face model and dataset cards from the Hub API and the card's own README.

The rendered page keeps the licence and paper tags inside buttons, which the reader drops as
controls, and a dataset page opens with rows of its viewer. The Hub API states the licence,
tags and counts as data, and the README is the card. Only the card URL itself is read this
way; file, commit, discussion and viewer pages stay with the browser.
Source: https://huggingface.co/docs/hub/api
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hearth.engine.adapters.common import document
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.adapters.source import split_front_matter
from hearth.engine.direct.client import RawResource
from hearth.models import Document, ScrapeOptions

_HOSTS = frozenset({"huggingface.co", "www.huggingface.co"})
_SITE = "https://huggingface.co"
# Account and repository names start with a letter or digit, so ".." is never one.
_NAME = re.compile(r"[A-Za-z0-9][\w.-]*")
# First path segments that are sections of the site, not an account that owns models.
_SECTIONS = frozenset(
    {
        "api", "blog", "chat", "collections", "datasets", "docs", "enterprise", "join",
        "learn", "login", "models", "new", "organizations", "papers", "posts", "pricing",
        "settings", "spaces", "tasks",
    }
)  # fmt: skip
_MAX_TAGS = 30


@dataclass(frozen=True, slots=True)
class Card:
    kind: Literal["model", "dataset"]
    repo: str

    @property
    def _prefix(self) -> str:
        return "datasets/" if self.kind == "dataset" else ""

    @property
    def page_url(self) -> str:
        return f"{_SITE}/{self._prefix}{self.repo}"

    @property
    def api_url(self) -> str:
        return f"{_SITE}/api/{self.kind}s/{self.repo}"

    @property
    def readme_url(self) -> str:
        return f"{self.page_url}/raw/main/README.md"

    @property
    def files_url(self) -> str:
        # Relative links in a card point at files of the repository.
        return f"{self.page_url}/resolve/main/"


def target(url: str) -> Card | None:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in _HOSTS:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if not all(_NAME.fullmatch(segment) for segment in segments):
        return None
    if len(segments) == 3 and segments[0] == "datasets":
        return Card("dataset", "/".join(segments[1:]))
    if len(segments) == 2 and segments[0].lower() not in _SECTIONS:
        return Card("model", "/".join(segments))
    return None


def _listed(value: object) -> tuple[str, ...]:
    # Card metadata is hand-written YAML: one value or a list, of any scalar type.
    if value is None:
        return ()
    values = value if isinstance(value, (list, tuple)) else (value,)
    return tuple(str(item) for item in values if isinstance(item, (str, int, float)))


class _CardData(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    license: tuple[str, ...] = ()
    license_name: tuple[str, ...] = ()
    license_link: tuple[str, ...] = ()
    language: tuple[str, ...] = ()
    base_model: tuple[str, ...] = ()

    @field_validator("*", mode="before")
    @classmethod
    def listed(cls, value: object) -> tuple[str, ...]:
        return _listed(value)


class _Weights(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    total: int | None = None


class _File(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    rfilename: str = ""


class _Repo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)
    id: str
    pipeline_tag: str | None = None
    library_name: str | None = None
    modified: str = Field(default="", alias="lastModified")
    downloads: int | None = None
    likes: int | None = None
    gated: bool | str = False
    tags: tuple[str, ...] = ()
    card: _CardData = Field(default=_CardData(), alias="cardData")
    safetensors: _Weights = _Weights()
    siblings: tuple[_File, ...] = ()

    @field_validator("card", "safetensors", mode="before")
    @classmethod
    def absent(cls, value: object) -> object:
        return {} if value is None else value

    @field_validator("tags", "siblings", mode="before")
    @classmethod
    def unlisted(cls, value: object) -> object:
        return () if value is None else value

    @field_validator("modified", mode="before")
    @classmethod
    def undated(cls, value: object) -> object:
        return "" if value is None else value

    def tagged(self, prefix: str) -> tuple[str, ...]:
        """Values of the Hub's `prefix:value` tags, in the order the Hub lists them."""
        marker = prefix + ":"
        values = (tag[len(marker) :] for tag in self.tags if tag.startswith(marker))
        return tuple(dict.fromkeys(values))


def _licence(repo: _Repo) -> str:
    names = repo.card.license or repo.tagged("license")
    text = ", ".join(names)
    # A custom licence is "other" plus its name and where its text is.
    custom = ", ".join(repo.card.license_name)
    link = next(iter(repo.card.license_link), "")
    if custom:
        text += f" ({f'[{custom}]({link})' if link else custom})"
    elif link:
        text += f" ([terms]({link}))"
    return text


def _papers(repo: _Repo) -> str:
    papers = [f"[arXiv:{ident}](https://arxiv.org/abs/{ident})" for ident in repo.tagged("arxiv")]
    papers += [f"[doi:{doi}](https://doi.org/{doi})" for doi in repo.tagged("doi")]
    return ", ".join(papers)


def _plain_tags(repo: _Repo) -> str:
    stated = {repo.pipeline_tag, repo.library_name, *repo.card.language}
    tags = [tag for tag in dict.fromkeys(repo.tags) if ":" not in tag and tag not in stated]
    more = f" (+{len(tags) - _MAX_TAGS} more)" if len(tags) > _MAX_TAGS else ""
    return ", ".join(tags[:_MAX_TAGS]) + more


def _access(repo: _Repo) -> str:
    if not repo.gated:
        return ""
    return "gated (manual approval)" if repo.gated == "manual" else "gated (accept terms to use)"


def _header(card: Card, repo: _Repo) -> list[str]:
    facts = [
        card.kind.capitalize(),
        repo.pipeline_tag,
        repo.library_name,
        f"updated {repo.modified[:10]}" if repo.modified else "",
        f"{repo.downloads:,} downloads last month" if repo.downloads is not None else "",
        f"{repo.likes:,} likes" if repo.likes is not None else "",
    ]
    total = repo.safetensors.total
    details = [
        ("License", _licence(repo)),
        ("Access", _access(repo)),
        ("Languages", ", ".join(repo.card.language or repo.tagged("language"))),
        ("Base model", ", ".join(repo.card.base_model)),
        ("Trained on", ", ".join(repo.tagged("dataset"))),
        ("Tasks", ", ".join(repo.tagged("task_categories"))),
        ("Size", ", ".join(repo.tagged("size_categories"))),
        ("Formats", ", ".join(repo.tagged("format"))),
        ("Modalities", ", ".join(repo.tagged("modality"))),
        ("Papers", _papers(repo)),
        ("Parameters", f"{total:,} (safetensors)" if total else ""),
        ("Tags", _plain_tags(repo)),
    ]
    files = f"Files ({len(repo.siblings)})" if repo.siblings else "Files"
    links = [f"[Card]({card.page_url})", f"[{files}]({card.page_url}/tree/main)"]
    lines = [f"# {repo.id}", "", " · ".join(fact for fact in facts if fact), ""]
    lines += [f"- {name}: {value}" for name, value in details if value]
    return [*lines, "", " · ".join(links)]


def is_repository(payload: bytes) -> bool:
    """Whether the Hub answered with a repository, so that anything else goes to the browser."""
    try:
        _Repo.model_validate_json(payload)
    except ValueError:
        return False
    return True


def parse(url: str, resources: Sequence[RawResource], options: ScrapeOptions) -> Document:
    card = target(url)
    if card is None or not resources:
        raise ValueError("Not a Hugging Face card capture")
    repo = _Repo.model_validate_json(resources[0].body)
    readme = resources[1].body.decode("utf-8", "replace") if len(resources) > 1 else ""
    # The front matter repeats the metadata above, with evaluation tables in YAML.
    _, body = split_front_matter(readme)
    body = readme_markdown(body, card.files_url, include_images=options.include_images)
    body = body.strip() or "This repository has no README card."
    markdown = "\n".join([*_header(card, repo), "", body])
    return document(url, repo.id, markdown, options, base_url=card.files_url)
