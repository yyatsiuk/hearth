"""What GitHub's code view pages share: their embedded page data and the README element.

The code view (a repository homepage, a folder at `/tree/<ref>/<path>`) embeds what it
shows as JSON in `<script type="application/json" data-target="react-app.embeddedData">`
and draws a README as GitHub's `markdown-body` article. `github_repo.py` reads homepages
from it, `github_tree.py` folders.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

from hearth.engine.content import ContentNode, ContentTree
from hearth.engine.extract.markdown import to_markdown
from hearth.engine.snapshot.dom import text_content
from hearth.engine.snapshot.page import Node, walk
from hearth.models import ScrapeOptions

log = logging.getLogger(__name__)

HOSTS = frozenset({"github.com", "www.github.com"})
NAME = re.compile(r"[A-Za-z0-9_.-]+")
# Names beyond this are counted, not listed (a monorepo root has about 70; a folder page
# lists up to 1,000).
MAX_NAMES = 200


class PageData(BaseModel):
    """A part of GitHub's page data: camelCase keys, unknown keys ignored."""

    model_config = ConfigDict(
        frozen=True, extra="ignore", alias_generator=to_camel, populate_by_name=True
    )


class TreeItem(PageData):
    name: str
    content_type: str = "file"


class LayoutRepo(PageData):
    default_branch: str = ""
    name: str = ""
    owner_login: str = ""


class LayoutRoute(PageData):
    repo: LayoutRepo = LayoutRepo()


def folder_page(url: str) -> tuple[str, str] | None:
    """Owner and name when `url` is a folder page: `/<owner>/<repo>/tree/<ref>[/<path>]`.

    A ref may hold slashes (`feature/x`), so where the ref ends is the page data's to say.
    """
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in HOSTS or parts.query:
        return None
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) < 4 or segments[2] != "tree":
        return None
    if not all(NAME.fullmatch(segment) for segment in segments[:2]):
        return None
    return segments[0], segments[1]


def embedded_data(root: Node) -> object | None:
    """The code view's page data as parsed JSON, or None when the page has none."""
    for node in walk(root):
        if node.tag != "script" or node.attrs.get("data-target") != "react-app.embeddedData":
            continue
        try:
            data: object = json.loads(text_content(node))
        except ValueError as error:
            log.info("GitHub page data is not JSON (%s)", type(error).__name__)
            return None
        return data
    return None


def link(text: str, url: str, options: ScrapeOptions) -> str:
    return f"[{text}]({url})" if options.include_links else text


def names_line(items: tuple[TreeItem, ...], total: int | None) -> str:
    """Names in the page's order, folders marked `/`, at most `MAX_NAMES`, the rest counted."""
    names = [item.name + ("/" if item.content_type == "directory" else "") for item in items]
    shown = names[:MAX_NAMES]
    count = max(total or 0, len(names))
    more = f" · and {count - len(shown):,} more" if count > len(shown) else ""
    return " · ".join(shown) + more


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


def readme_markdown(tree: ContentTree, rich_text: str | None, options: ScrapeOptions) -> str | None:
    """The README the page shows as Markdown: the page's own element, else the page data's
    rendered copy; None when neither is there."""
    node = _readme_node(tree.root)
    if node is not None:
        return to_markdown(ContentTree(node, tree.base_url, tree.diagrams), options)
    if rich_text:
        # Imported here: the adapters' module imports documents, which imports this one.
        from hearth.engine.adapters.common import html_tree  # noqa: PLC0415

        return to_markdown(html_tree(rich_text, tree.base_url), options)
    return None
