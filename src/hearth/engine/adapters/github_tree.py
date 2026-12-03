"""A GitHub folder page (`/<owner>/<repo>/tree/<ref>/<path>`) as its names and README.

Read as any other page, a folder was mostly page furniture: 204 words for pallets/flask's
`src/flask` in the browser, its 21 names inside a table that repeats a commit message and
an age per row under "Repository navigation", "Directory actions" and "Latest commit";
83 words over plain HTTP, where each name came three times and no message at all. A folder
of more than 1,000 entries (DefinitelyTyped's `types`, 8,582) listed the first 1,000 rows
and not that the rest were left out.

The page carries what it shows as data, as the homepage does (`github_page.py`): the
folder route of the code view's page data (`codeViewTreeRoute`) holds the path, the ref,
the entries in the page's order with their kind, how many there are in all, and the
folder's README. The README is taken from the page's own `markdown-body` element when it
has one, so its Markdown is the page reading's; the page data's rendered copy otherwise.
The top level at a ref (`/tree/<ref>`) carries the homepage's overview and is read by
`github_repo.py`. When the data is missing or does not parse, or names a README the page
does not show, the page is read as before.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from pydantic import ValidationError, field_validator

from hearth.engine.adapters.github_page import (
    LayoutRoute,
    PageData,
    TreeItem,
    embedded_data,
    folder_page,
    link,
    names_line,
    readme_markdown,
)
from hearth.engine.adapters.github_repo import RepositoryReading
from hearth.engine.content import ContentTree
from hearth.engine.snapshot.page import PageSnapshot
from hearth.models import ScrapeOptions

log = logging.getLogger(__name__)

_KINDS = {"branch": "Branch", "tag": "Tag"}


def _object_or_none(value: object) -> object:
    return value if isinstance(value, dict) else None


class _Readme(PageData):
    display_name: str = "README"
    rich_text: str | None = None


class _Tree(PageData):
    items: tuple[TreeItem, ...] = ()
    total_count: int | None = None
    readme: _Readme | None = None

    _optional = field_validator("readme", mode="before")(_object_or_none)


class _Ref(PageData):
    name: str = ""
    ref_type: str = ""
    current_oid: str = ""


class _Route(PageData):
    path: str
    ref_info: _Ref = _Ref()
    tree: _Tree


class _Payload(PageData):
    code_view_tree_route: _Route
    code_view_layout_route: LayoutRoute = LayoutRoute()


class _Embedded(PageData):
    payload: _Payload


def _route(snapshot: PageSnapshot) -> tuple[_Payload, str] | None:
    """The page data and the folder's path, for a folder below the top level."""
    data = embedded_data(snapshot.root)
    if data is None:
        return None
    try:
        page = _Embedded.model_validate(data).payload
    except ValidationError as error:
        # GitHub changed its page data: read the page as any other.
        log.info("GitHub folder payload did not parse (%s)", type(error).__name__)
        return None
    path = page.code_view_tree_route.path.strip("/")
    return (page, path) if path else None


def _header(page: _Payload, repository: str, path: str, options: ScrapeOptions) -> str:
    ref = page.code_view_tree_route.ref_info
    commit = ref.current_oid[:7]
    at = f"{_KINDS.get(ref.ref_type, 'Ref')} {ref.name}" if ref.name else ""
    lines = [
        f"- Folder `{path}` in {link(repository, f'https://github.com/{repository}', options)}",
        f"- {at}{f', commit {commit}' if commit else ''}" if at else "",
    ]
    return f"# {repository}/{path}\n\n" + "\n".join(line for line in lines if line)


def _names(page: _Payload, repository: str, path: str) -> str:
    route = page.code_view_tree_route
    items, total = route.tree.items, route.tree.total_count
    parts = [f"# Files in {path}", names_line(items, total)]
    if total is not None and total > len(items):
        # GitHub's own page lists the first 1,000 entries of a larger folder.
        parts.append(
            f"The page lists {len(items):,} of this folder's {total:,} entries; "
            f"the other {total - len(items):,} are not on it."
        )
    if items and route.ref_info.name:
        base = f"https://github.com/{repository}"
        where = quote(f"{route.ref_info.name}/{path}")
        parts.append(
            f"A file opens at {base}/blob/{where}/<name>, a folder at {base}/tree/{where}/<name>."
        )
    return "\n\n".join(parts)


def reading(
    snapshot: PageSnapshot, tree: ContentTree, options: ScrapeOptions
) -> RepositoryReading | None:
    """A folder page as header, names and README; None reads it as before."""
    repository = folder_page(snapshot.final_url) or folder_page(snapshot.url)
    found = _route(snapshot) if repository else None
    if repository is None or found is None:
        return None
    page, path = found
    layout = page.code_view_layout_route.repo
    owner, name = (layout.owner_login, layout.name) if layout.owner_login else repository
    readme_data = page.code_view_tree_route.tree.readme
    readme = readme_markdown(tree, readme_data.rich_text, options) if readme_data else ""
    if readme is None:
        log.info("GitHub folder page without its README element; read as before")
        return None
    full_name = f"{owner}/{name}"
    parts = [
        _header(page, full_name, path, options),
        _names(page, full_name, path),
        readme.strip() or "This folder has no README.",
    ]
    meta = {
        "repository": full_name,
        "default_branch": layout.default_branch,
        "folder": path,
        "ref": page.code_view_tree_route.ref_info.name,
    }
    return RepositoryReading("\n\n".join(parts), {k: v for k, v in meta.items() if v})
