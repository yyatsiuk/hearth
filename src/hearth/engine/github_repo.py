"""A GitHub repository homepage as facts, README and top-level names.

The rendered page is read as any other: its distilled Markdown was 4,100 tokens for
pola-rs/polars, two thirds of it a file table with a commit message and link per row, the
README last and the About box (description, topics, licence, release) missing. An agent
asking for the first 1,500 characters got navigation and four table rows.

The page carries what it shows as data: GitHub's code view embeds a JSON payload
(`<script type="application/json" data-target="react-app.embeddedData">`) with the About
box (`sidebarAboutData`: description, website, topics, stars, forks, watchers, licence,
archived, fork parent), the default branch, the commit count and the top-level tree. Two
facts are only in the markup: the latest release (a link to `/<owner>/<repo>/releases/
tag/<tag>` holding a `<relative-time datetime>`) and the last commit's time (the
`relative-time` inside `data-testid="latest-commit"`); the archive date is the banner
text. The README is the `markdown-body` article (a plain-text README is a `div.plain` in
`SharedMarkdownContent`) taken from the page's own distilled tree, so its Markdown is the
same as before, word for word; the payload's rendered README is used only when the page
has no such element.

No API quota is spent: the REST API needs four requests a homepage out of 60 an hour for
the whole machine, shared with the issue, pull request and README routes. When the
payload is missing or does not parse, or a README the payload names is not on the page,
the page is read as before.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from pydantic.alias_generators import to_camel

from hearth.engine.content import ContentNode, ContentTree
from hearth.engine.markdown import to_markdown
from hearth.engine.snapshot import Node, PageSnapshot, text_content, walk
from hearth.models import ScrapeOptions

log = logging.getLogger(__name__)

_HOSTS = frozenset({"github.com", "www.github.com"})
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_ARCHIVED = re.compile(r"This repository was archived by the owner on ([^.]+)\.")
# Top-level names beyond this are counted, not listed (a monorepo root has about 70).
_MAX_NAMES = 200


class _Data(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="ignore", alias_generator=to_camel, populate_by_name=True
    )


def _object_or_none(value: object) -> object:
    # An optional part of the page data may be `false` or absent instead of an object
    # (sindresorhus/awesome: `"releases": false`); it then counts as absent.
    return value if isinstance(value, dict) else None


class _Item(_Data):
    name: str
    content_type: str = "file"


class _Tree(_Data):
    items: tuple[_Item, ...] = ()
    total_count: int | None = None


class _Ref(_Data):
    name: str = ""


class _Topic(_Data):
    name: str


class _License(_Data):
    spdx_id: str | None = None
    name: str | None = None


class _Parent(_Data):
    url: str = ""


class _AboutRepo(_Data):
    is_fork: bool = False
    is_archived: bool = False
    is_mirror: bool = False
    is_template: bool = False
    license: _License | None = None
    parent_repo: _Parent | None = None

    _optional = field_validator("license", "parent_repo", mode="before")(_object_or_none)


class _Releases(_Data):
    release_count: int | None = None
    tag_count: int | None = None


class _Sections(_Data):
    releases: _Releases | None = None

    _optional = field_validator("releases", mode="before")(_object_or_none)


class _About(_Data):
    description: str | None = None
    website: str | None = None
    topics: tuple[_Topic, ...] = ()
    stargazer_count: int | None = None
    watcher_count: int | None = None
    forks_count: int | None = None
    sections: _Sections | None = None
    repo: _AboutRepo = _AboutRepo()

    _optional = field_validator("sections", mode="before")(_object_or_none)


class _File(_Data):
    path: str = ""
    preferred_file_type: str | None = None
    rich_text: str | None = None


class _Overview(_Data):
    commit_count: str | None = None
    overview_files: tuple[_File, ...] = ()
    sidebar_about_data: _About | None = None

    _optional = field_validator("sidebar_about_data", mode="before")(_object_or_none)


class _RepoRoute(_Data):
    ref_info: _Ref = _Ref()
    tree: _Tree = _Tree()
    overview: _Overview


class _LayoutRepo(_Data):
    default_branch: str = ""
    name: str = ""
    owner_login: str = ""


class _LayoutRoute(_Data):
    repo: _LayoutRepo = _LayoutRepo()


class _Payload(_Data):
    code_view_repo_route: _RepoRoute
    code_view_layout_route: _LayoutRoute = _LayoutRoute()


class _Embedded(_Data):
    payload: _Payload


@dataclass(frozen=True, slots=True)
class RepositoryReading:
    markdown: str
    meta: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Release:
    tag: str
    url: str
    date: str


def homepage(url: str) -> tuple[str, str] | None:
    """Owner and name when `url` is a repository's homepage (not a tab, file or query)."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in _HOSTS or parts.query:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) != 2 or not all(_NAME.fullmatch(segment) for segment in segments):
        return None
    return segments[0], segments[1]


def _payload(root: Node) -> _Payload | None:
    for node in walk(root):
        if node.tag != "script" or node.attrs.get("data-target") != "react-app.embeddedData":
            continue
        try:
            return _Embedded.model_validate(json.loads(text_content(node))).payload
        except (ValueError, ValidationError) as error:
            # GitHub changed its page data: read the page as any other.
            log.info("GitHub repository payload did not parse (%s)", type(error).__name__)
            return None
    return None


def _datetime(node: Node) -> str:
    times = (n.attrs.get("datetime", "") for n in walk(node) if n.tag == "relative-time")
    return next((value[:10] for value in times if value), "")


def _release(root: Node, owner: str, name: str) -> _Release | None:
    prefix = f"/{owner}/{name}/releases/tag/".lower()
    for node in walk(root):
        if node.tag != "a":
            continue
        path = urlsplit(node.attrs.get("href", "")).path
        if path.lower().startswith(prefix) and (date := _datetime(node)):
            tag = unquote(path[len(prefix) :])
            return _Release(tag, f"https://github.com{path}", date)
    return None


def _last_commit(root: Node) -> str:
    for node in walk(root):
        if node.attrs.get("data-testid") == "latest-commit":
            return _datetime(node)
    return ""


def _archived_on(root: Node) -> str:
    for node in walk(root):
        if node.tag == "#text" and (match := _ARCHIVED.search(node.text)):
            return match[1].strip()
    return ""


def _link(text: str, url: str, options: ScrapeOptions) -> str:
    return f"[{text}]({url})" if options.include_links else text


def _count(value: int | None, noun: str) -> str:
    if value is None:
        return ""
    return f"{value:,} {noun if value != 1 else noun.removesuffix('s')}"


def _joined(*parts: str) -> str:
    return " · ".join(part for part in parts if part)


def _facts(
    page: _Payload, root: Node, repository: tuple[str, str], options: ScrapeOptions
) -> list[str]:
    about = page.code_view_repo_route.overview.sidebar_about_data or _About()
    owner, name = repository
    branch = (
        page.code_view_layout_route.repo.default_branch or page.code_view_repo_route.ref_info.name
    )
    commits = page.code_view_repo_route.overview.commit_count
    last_commit = _last_commit(root)
    license_ = about.repo.license
    release = _release(root, owner, name)
    releases = about.sections.releases if about.sections and about.sections.releases else None
    lines = [
        ("Homepage", _link(about.website, about.website, options) if about.website else ""),
        ("Topics", ", ".join(topic.name for topic in about.topics)),
        ("License", _licence(license_)),
        (
            "Stars",
            _joined(
                f"{about.stargazer_count:,}" if about.stargazer_count is not None else "",
                _count(about.forks_count, "forks"),
                _count(about.watcher_count, "watching"),
            ),
        ),
        (
            "Default branch",
            _joined(
                branch,
                f"{commits} {'commit' if commits == '1' else 'commits'}" if commits else "",
                f"last commit {last_commit}" if last_commit else "",
            ),
        ),
        ("Latest release" if release else "Releases", _release_line(release, releases, options)),
    ]
    facts = [f"- {label}: {value}" for label, value in lines if value]
    if about.repo.is_archived:
        archived_on = _archived_on(root)
        facts.append(f"- Archived{f' on {archived_on}' if archived_on else ''}: read-only")
    parent = about.repo.parent_repo.url.strip("/") if about.repo.parent_repo else ""
    if about.repo.is_fork and parent:
        facts.append(f"- Fork of {_link(parent, f'https://github.com/{parent}', options)}")
    if about.repo.is_mirror:
        facts.append("- Mirror of a repository hosted elsewhere")
    if about.repo.is_template:
        facts.append("- Template repository")
    return facts


def _licence(license_: _License | None) -> str:
    if license_ is None or not (license_.spdx_id or license_.name):
        return ""
    if license_.spdx_id and license_.name and license_.spdx_id != "NOASSERTION":
        return f"{license_.spdx_id} ({license_.name})"
    return license_.name or license_.spdx_id or ""


def _release_line(
    release: _Release | None, releases: _Releases | None, options: ScrapeOptions
) -> str:
    counts = _joined(
        _count(releases.release_count, "releases") if releases else "",
        _count(releases.tag_count, "tags") if releases else "",
    )
    if release is None:
        # The release box is drawn by the page's script: a plain HTTP read has the counts
        # only, and "none" is said only when the page data counts no release.
        if releases is None:
            return ""
        tags = _count(releases.tag_count, "tags")
        return _joined("none", tags) if releases.release_count == 0 else counts
    return _joined(f"{_link(release.tag, release.url, options)}, {release.date}", counts)


def _readme_node(node: ContentNode) -> ContentNode | None:
    # A Markdown README is GitHub's `markdown-body` article; plain text sits in a div.plain.
    pending = [node]
    shared: ContentNode | None = None
    while pending:
        current = pending.pop()
        classes = current.attrs.get("class", "").split()
        if "markdown-body" in classes:
            return current
        if shared is None and "SharedMarkdownContent" in classes:
            shared = current
        pending.extend(reversed(current.children))
    return shared


def _readme(page: _Payload, tree: ContentTree, options: ScrapeOptions) -> str | None:
    """The README's Markdown, "" when the repository has none, None when it is not found."""
    files = page.code_view_repo_route.overview.overview_files
    readme = next((f for f in files if f.preferred_file_type == "readme"), None)
    if readme is None:
        return ""
    node = _readme_node(tree.root)
    if node is not None:
        return to_markdown(ContentTree(node, tree.base_url, tree.diagrams), options)
    if readme.rich_text:
        # Imported here: the adapters' module imports documents, which imports this one.
        from hearth.engine.adapters.common import html_tree  # noqa: PLC0415

        fragment = html_tree(readme.rich_text, tree.base_url)
        return to_markdown(fragment, options)
    return None


def _names(page: _Payload) -> str:
    tree = page.code_view_repo_route.tree
    names = [item.name + ("/" if item.content_type == "directory" else "") for item in tree.items]
    shown = names[:_MAX_NAMES]
    total = max(tree.total_count or 0, len(names))
    more = f" · and {total - len(shown):,} more" if total > len(shown) else ""
    return " · ".join(shown) + more


def reading(
    snapshot: PageSnapshot, tree: ContentTree, options: ScrapeOptions
) -> RepositoryReading | None:
    """The repository homepage as header, README and top-level names; None reads it as before."""
    repository = homepage(snapshot.final_url) or homepage(snapshot.url)
    if repository is None:
        return None
    page = _payload(snapshot.root)
    if page is None:
        return None
    layout = page.code_view_layout_route.repo
    if layout.owner_login and layout.name:
        repository = (layout.owner_login, layout.name)
    readme = _readme(page, tree, options)
    if readme is None:
        log.info("GitHub repository page without its README element; read as before")
        return None
    owner, name = repository
    about = page.code_view_repo_route.overview.sidebar_about_data or _About()
    description = " ".join((about.description or "").split())
    branch = layout.default_branch or page.code_view_repo_route.ref_info.name
    parts = [f"# {owner}/{name}"]
    parts += [description] if description else []
    parts.append("\n".join(_facts(page, snapshot.root, repository, options)))
    parts.append(readme.strip() or "This repository has no README.")
    names = _names(page)
    if names:
        tree_url = f"https://github.com/{owner}/{name}/tree/{branch}" if branch else ""
        heading = f"# Files at the top level{f' of {branch}' if branch else ''}"
        browse = f"\n\n{_link('Browse the files', tree_url, options)}" if tree_url else ""
        parts.append(f"{heading}\n\n{names}{browse}")
    meta = {
        "repository": f"{owner}/{name}",
        "default_branch": branch,
        "license": _licence(about.repo.license),
        "stars": str(about.stargazer_count) if about.stargazer_count is not None else "",
    }
    markdown = "\n\n".join(part for part in parts if part)
    return RepositoryReading(markdown, {key: value for key, value in meta.items() if value})
