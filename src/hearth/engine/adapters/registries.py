"""Public npm and PyPI project descriptions, with no package downloads."""

import re
import textwrap
from urllib.parse import quote, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from hearth.engine.adapters.common import document
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.adapters.source import close_fences
from hearth.engine.direct import RawResource
from hearth.engine.markdown import fence
from hearth.models import Document, ScrapeOptions


class _Npm(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    readme: str = ""
    description: str = ""
    version: str | None = None
    tags: dict[str, str] = Field(default_factory=dict, alias="dist-tags")
    homepage: str | None = None


class _PackageFile(BaseModel):
    name: str


class _PackageFiles(BaseModel):
    files: tuple[_PackageFile, ...]


def npm_version_source(payload: bytes) -> str | None:
    metadata = _Npm.model_validate_json(payload)
    if metadata.readme.strip():
        return None
    if not re.fullmatch(r"(?:@[\w.-]+/)?[\w.-]+", metadata.name) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?", metadata.version or ""
    ):
        raise ValueError("npm endpoint returned invalid package name or version")
    return quote(metadata.name, safe="@/") + "@" + quote(metadata.version or "", safe=".+-")


def npm_readme_path(payload: bytes) -> str:
    files = _PackageFiles.model_validate_json(payload).files
    names = [
        entry.name
        for entry in files
        if re.fullmatch(r"/readme(?:\.(?:md|markdown|rst|txt))?", entry.name, re.I)
    ]
    if not names:
        raise ValueError("npm published package has no root README")
    return sorted(names, key=lambda name: (not name.lower().endswith(".md"), name))[0]


def parse_npm(url: str, resources: tuple[RawResource, ...], options: ScrapeOptions) -> Document:
    package = _Npm.model_validate_json(resources[0].body)
    if len(resources) > 1:
        package = package.model_copy(
            update={"readme": resources[-1].body.decode("utf-8", errors="replace")}
        )
    return parse(url, "npm", package, options)


class _Project(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    version: str
    description: str
    description_content_type: str | None = None
    project_urls: dict[str, str] | None = None


class _PyPI(BaseModel):
    info: _Project


def target(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    if parts.hostname in {"npmjs.com", "www.npmjs.com"}:
        match = re.match(r"^/package/((?:@[\w.-]+/)?[\w.-]+)/?$", parts.path)
        if match:
            return "npm", "https://registry.npmjs.org/" + quote(match[1], safe="")
    # The registries' own API address of a package (its latest metadata, not one version's)
    # reads as its page does, version first: rendered as raw JSON, PyPI's torch document
    # held no version in its first 30,000 of 895,757 characters (answers eval 2026-11-19).
    if parts.hostname == "registry.npmjs.org":
        match = re.match(r"^/((?:@[\w.-]+(?:/|%2[fF]))?[\w.-]+)(?:/latest)?/?$", parts.path)
        if match and not match[1].startswith(("-", ".")):
            name = re.sub(r"%2[fF]", "/", match[1])
            return "npm", "https://registry.npmjs.org/" + quote(name, safe="")
    if parts.hostname == "pypi.org":
        match = re.match(r"^/(?:project/([\w.-]+)|pypi/([\w.-]+)/json)/?$", parts.path)
        if match:
            return "pypi", f"https://pypi.org/pypi/{match[1] or match[2]}/json"
    return None


def rst_markdown(source: str) -> str:
    """Preserve prose and literal blocks in common PyPI RST descriptions (requests eval)."""
    lines = source.splitlines()
    result: list[str] = []
    levels: dict[str, int] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if i + 1 < len(lines) and re.fullmatch(r"[=~^#-]{3,}", lines[i + 1]):
            marker = lines[i + 1][0]
            level = levels.setdefault(marker, min(6, len(levels) + 1))
            result.append("#" * level + " " + line)
            i += 2
            continue
        directive = re.match(r"\s*\.\. (?:code-block|code)::\s*(\S*)", line)
        if directive or line.endswith("::"):
            if not directive:
                result.append(line[:-1])
            i += 1
            while i < len(lines) and not lines[i].strip():
                i += 1
            block = []
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                block.append(lines[i])
                i += 1
            result.append(
                fence(
                    textwrap.dedent("\n".join(block)).rstrip("\n"),
                    directive[1] if directive else "",
                )
            )
            continue
        # Image directives are not text content; keep descriptions and source links.
        if re.match(r"\s*\.\. (?:\|.*\| )?(?:image|figure)::", line):
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                i += 1
            continue
        line = re.sub(r"`([^`<>]+)\s+<(https?://[^>]+)>`_", r"[\1](\2)", line)
        result.append(line)
        i += 1
    return "\n".join(result)


def parse(url: str, name: str, payload: object, options: ScrapeOptions) -> Document:
    if name == "npm":
        npm = _Npm.model_validate(payload)
        version = npm.version or npm.tags.get("latest", "unknown")
        readme = readme_markdown(
            close_fences(npm.readme), url, include_images=options.include_images
        )
        body = f"# {npm.name}\n\nLatest version: {version}\n\n{npm.description}\n\n{readme}"
        if npm.homepage:
            body += f"\n\n[Homepage]({npm.homepage})"
        return document(url, npm.name, body, options)
    info = _PyPI.model_validate(payload).info
    description = close_fences(info.description)
    # The type may carry parameters: "text/markdown; charset=UTF-8; variant=GFM".
    content_type = (info.description_content_type or "").split(";")[0].strip().lower()
    if content_type == "text/markdown":
        description = readme_markdown(description, url, include_images=options.include_images)
    else:
        description = close_fences(rst_markdown(info.description))
    body = f"# {info.name}\n\nLatest version: {info.version}\n\n{description}"
    body += "\n\n" + "\n".join(
        f"- [{label}]({target})" for label, target in (info.project_urls or {}).items()
    )
    return document(url, info.name, body, options)
