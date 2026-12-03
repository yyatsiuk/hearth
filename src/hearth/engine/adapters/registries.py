"""Public npm and PyPI project descriptions, with no package downloads."""

import re
import textwrap
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hearth.engine.adapters.common import document
from hearth.engine.adapters.package_stats import PyCount, npm_week, project_name
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.adapters.research_data import PackageSearch
from hearth.engine.adapters.source import close_fences
from hearth.engine.direct.client import RawResource
from hearth.engine.extract.markdown import fence
from hearth.models import Document, ScrapeOptions


class _Npm(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    readme: str = ""
    description: str = ""
    version: str | None = None
    tags: dict[str, str] = Field(default_factory=dict, alias="dist-tags")
    homepage: str | None = None
    license: str | dict[str, object] | None = None
    repository: str | dict[str, object] | None = None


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
    requires_python: str | None = None
    description_content_type: str | None = None
    project_urls: dict[str, str] | None = None

    license: str | None = None
    license_expression: str | None = None
    classifiers: tuple[str, ...] = ()


class _Upload(BaseModel):
    upload_time_iso_8601: str | None = None


class _PyPI(BaseModel):
    urls: tuple[_Upload, ...] = ()
    info: _Project


def target(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    if parts.hostname in {"npmjs.com", "www.npmjs.com"}:
        match = re.match(r"^/package/((?:@[\w.-]+/)?[\w.-]+)/?$", parts.path)
        if match:
            return "npm", "https://registry.npmjs.org/" + quote(match[1], safe="")
    if parts.netloc == "api.npmjs.org" and not parts.query and not parts.fragment:
        match = re.fullmatch(
            r"/downloads/point/last-week/((?:@[\w.-]+/)?[\w.-]+)", unquote(parts.path)
        )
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


def record_address(url: str) -> str | None:
    """The native manifest for a registry record or a Python package project page."""
    try:
        registry = target(url)
    except ValueError:
        # The batch reader classifies malformed addresses individually.
        return None
    if registry is None:
        return None
    name, endpoint = registry
    if name == "pypi":
        return endpoint
    record = endpoint + "/latest"
    return record if unquote(url.rstrip("/")) == unquote(record) else None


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
    project = _PyPI.model_validate(payload)
    release = _release(project)
    body = "\n\n".join(
        (
            "# " + project.info.name,
            " · ".join(release.values()),
            _description(url, project.info, options),
        )
    )
    doc = document(url, project.info.name, body, options)
    return doc.model_copy(update={"meta": release})


def _release(project: _PyPI) -> dict[str, str]:
    published = min(
        (f.upload_time_iso_8601 for f in project.urls if f.upload_time_iso_8601), default=None
    )
    return {
        "release_version": f"Latest version: {project.info.version}",
        "release_date": f"Published (first file): {published or 'not supplied'}",
        "release_python": f"Requires-Python: {project.info.requires_python or 'not supplied'}",
    }


def _description(url: str, info: _Project, options: ScrapeOptions) -> str:
    description = close_fences(info.description)
    # The type may carry parameters: "text/markdown; charset=UTF-8; variant=GFM".
    content_type = (info.description_content_type or "").split(";")[0].strip().lower()
    if content_type == "text/markdown":
        description = readme_markdown(description, url, include_images=options.include_images)
    else:
        description = close_fences(rst_markdown(info.description))
    return (
        description
        + "\n\n"
        + "\n".join(f"- [{label}]({target})" for label, target in (info.project_urls or {}).items())
    )


def _text_field(value: str | dict[str, object] | None, key: str) -> str:
    field = value.get(key) if isinstance(value, dict) else value
    return field if isinstance(field, str) else ""


def npm_record(url: str, resources: tuple[RawResource, ...], options: ScrapeOptions) -> Document:
    raw = resources[0]
    package = _Npm.model_validate_json(raw.body)
    weekly = npm_week(resources, package.name)
    repo = _text_field(package.repository, "url").removeprefix("git+")
    parts = [
        f"Latest version: {package.version or package.tags.get('latest', 'unavailable')}",
        f"License: {_text_field(package.license, 'type') or 'not supplied'}",
        f"Repository: {repo or 'not supplied'}",
    ]
    extra = "Search-index release date unavailable."
    indexed = next((r for r in resources if urlsplit(r.url).path == "/-/v1/search"), None)
    if indexed:
        try:
            rows = PackageSearch.model_validate_json(indexed.body).objects
        except ValidationError:
            rows = ()
        for row in rows:
            if row.package.name == package.name and row.package.version == package.version:
                parts = [row.facts(weekly=weekly is None)]
                if not row.package.license and package.license:
                    parts.append("License: " + _text_field(package.license, "type"))
                if not row.package.links.get("repository") and package.repository:
                    parts.append(
                        "Repository: " + _text_field(package.repository, "url").removeprefix("git+")
                    )
                extra = f"[npm search index]({indexed.url})"
                break
    if weekly:
        parts.append(weekly)
    body = "\n\n".join(
        (
            f"# {package.name}",
            f"npm registry · As of {raw.fetched_at.date()} UTC",
            " · ".join(parts),
            package.description,
            extra,
            f"[Release metadata]({raw.url}) · Full view includes the README.",
        )
    )
    if urlsplit(url).hostname in {"npmjs.com", "www.npmjs.com"}:
        readme = next(
            (
                r.body.decode("utf-8", "replace")
                for r in resources
                if urlsplit(r.url).netloc == "cdn.jsdelivr.net"
            ),
            package.readme,
        )
        body += "\n\n" + readme_markdown(
            close_fences(readme), url, include_images=options.include_images
        )
        if package.homepage:
            body += f"\n\n[Homepage]({package.homepage})"
    return document(url, package.name, body, options)


def pypi_record(url: str, resources: tuple[RawResource, ...], options: ScrapeOptions) -> Document:
    from hearth.engine.changes.registry import parse_pypi_metadata  # noqa: PLC0415

    raw = resources[0]
    project = _PyPI.model_validate_json(raw.body)
    info = project.info
    license_name = info.license_expression or next(
        (
            c.rsplit(" :: ", 1)[-1]
            for c in info.classifiers
            if c.startswith("License ::") and c.count(" :: ") >= 2
        ),
        None,
    )
    if not license_name and info.license:
        # The legacy license field can contain the complete license text.
        license_name = info.license.strip().splitlines()[0][:160] if info.license.strip() else None
    repository, _ = parse_pypi_metadata(raw.body)
    release = _release(project)
    facts = [f"PyPI · As of {raw.fetched_at.date()} UTC", *release.values()]
    if license_name:
        facts.append("License: " + license_name)
    if repository:
        facts.append("Repository: " + repository)
    count = ""
    if len(resources) > 1:
        try:
            metric = PyCount.model_validate_json(resources[1].body)
            if project_name(info.name) == project_name(metric.package):
                count = (
                    f"Weekly downloads: {metric.data.last_week} ([PyPI Stats]({resources[1].url}), "
                    f"as of {resources[1].fetched_at.date()})"
                )
        except ValidationError:
            count = ""
    facts.append(count or "Weekly downloads unavailable.")
    body = "\n\n".join(
        (
            f"# {info.name}",
            " · ".join(facts),
            f"[Project metadata]({raw.url}) · Full view includes the project description.",
        )
    )
    if urlsplit(url).path.startswith("/project/"):
        body += "\n\n" + _description(url, info, options)
    release.update(
        release_license=f"License: {license_name or 'not supplied'}",
        release_repo=f"Repository: {repository or 'not supplied'}",
        release_downloads=count or "Weekly downloads unavailable.",
    )
    doc = document(url, info.name, body, options)
    return doc.model_copy(update={"meta": release})
