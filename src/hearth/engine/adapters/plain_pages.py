"""Adapter pages whose plain HTML can show that it holds the whole page.

Asked when an API's limit is used up (engine/ladder/public.py). Only positive evidence in
the response counts: an unknown layout, a missing count or a part still to load means the
browser reads the page. A site without an entry here is read as before.
"""

import logging
import re
from collections.abc import Callable

import lxml.html
from pydantic import BaseModel, ConfigDict, Field

from hearth.engine.adapters import github

log = logging.getLogger(__name__)

# GitHub's issue page carries the thread it draws as JSON beside the markup.
_GITHUB_DATA = re.compile(
    rb'<script type="application/json" data-target="react-app.embeddedData">(.*?)</script>', re.S
)


class _Data(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class _Comment(_Data):
    # A minimised comment is in the data but folded away in the markup.
    databaseId: int
    isHidden: bool
    isMinimized: bool = False


class _Entry(_Data):
    comment: _Comment | None = None


class _Conversation(_Data):
    complete: bool
    commentContinuation: str | None = None
    entries: tuple[_Entry, ...]


class _Node(_Data):
    """A timeline item; only an `IssueComment` needs the two comment fields."""

    typename: str = Field(alias="__typename")
    databaseId: int | None = None
    isHidden: bool | None = None
    isMinimized: bool = False


class _Edge(_Data):
    node: _Node


class _Timeline(_Data):
    edges: tuple[_Edge, ...]


class _Issue(_Data):
    """The two shapes seen on 2026-12-24: a `conversation`, or `timelineItems`."""

    bodyHTML: str
    conversation: _Conversation | None = None
    totalCommentsCount: int | None = None
    timelineItems: _Timeline | None = None
    backTimelineItems: _Timeline | None = None


class _Repository(_Data):
    issue: _Issue


class _Query(_Data):
    repository: _Repository


class _Route(_Data):
    data: _Query


class _Payload(_Data):
    issueViewerRoute: _Route


class _Page(_Data):
    payload: _Payload


def _conversation_comments(talk: _Conversation, total: int) -> list[int] | None:
    comments = [entry.comment for entry in talk.entries if entry.comment is not None]
    if talk.commentContinuation or not talk.complete or len(comments) < total:
        return None
    if any(comment.isHidden or comment.isMinimized for comment in comments):
        return None
    return [comment.databaseId for comment in comments]


def _timeline_comments(windows: tuple[_Timeline, ...], total: int) -> list[int] | None:
    """The comments of the timeline, when all the page counts are here and none is hidden.

    Other timeline events may still be to load: the API reading this stands in for has
    only the issue and its comments too.
    """
    comments: dict[int, _Node] = {}
    for window in windows:
        for edge in window.edges:
            if (node := edge.node).typename != "IssueComment":
                continue
            if node.databaseId is None or node.isHidden is None:
                return None
            comments[node.databaseId] = node
    hidden = any(node.isHidden or node.isMinimized for node in comments.values())
    return list(comments) if len(comments) == total and not hidden else None


def _counted_comments(issue: _Issue) -> list[int] | None:
    if (total := issue.totalCommentsCount) is None:
        return None
    if issue.conversation is not None:
        return _conversation_comments(issue.conversation, total)
    if issue.timelineItems is None:
        return None
    windows = (issue.timelineItems, issue.backTimelineItems)
    return _timeline_comments(tuple(w for w in windows if w is not None), total)


def _bare(element: lxml.html.HtmlElement) -> str:
    return "".join(element.text_content().split())


def _drawn(body: bytes, comments: list[int], text_html: str) -> bool:
    """Whether the markup, which is what gets read, has what the data lists.

    The data can hold a comment the markup lacks. A drawn comment carries its anchor; the
    issue's own text has none, so it is compared with what its viewer shows.
    """
    root = lxml.html.fromstring(body, parser=lxml.html.HTMLParser(encoding="utf-8"))
    anchors = set(root.xpath("//@id"))
    if any(f"issuecomment-{number}" not in anchors for number in comments):
        return False
    wanted = _bare(lxml.html.fromstring(f"<div>{text_html}</div>"))
    viewers = root.xpath('//*[@data-testid="issue-body-viewer"]')
    return not wanted or any(wanted in _bare(viewer) for viewer in viewers)


def _whole_issue(body: bytes) -> bool:
    found = _GITHUB_DATA.search(body)
    if found is None:
        return False
    try:
        issue = _Page.model_validate_json(found[1]).payload.issueViewerRoute.data.repository.issue
    except ValueError as error:
        log.info("GitHub issue page data is not as expected (%s)", type(error).__name__)
        return False
    comments = _counted_comments(issue)
    return comments is not None and _drawn(body, comments, issue.bodyHTML)


def whole_check(url: str) -> Callable[[bytes], bool] | None:
    """How to tell that the plain HTML of `url` is the whole page, when that can be told."""
    target = github.target(url)
    return _whole_issue if target is not None and target[0] == "issues" else None
