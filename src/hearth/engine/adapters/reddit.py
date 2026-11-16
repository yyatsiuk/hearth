"""Reddit's public JSON tree, including replies returned by morechildren."""

from __future__ import annotations

import html
import re
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter

from hearth.engine.adapters.common import attribution, document, nested_comment
from hearth.engine.adapters.source import close_fences
from hearth.models import Document, ScrapeOptions


class Data(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str = ""
    name: str = ""
    parent_id: str = ""
    title: str = ""
    selftext: str = ""
    body: str = ""
    author: str | None = None
    score: int | None = None
    created_utc: float | None = None
    replies: Listing | str = ""
    children: tuple[str, ...] = ()


class Thing(BaseModel):
    model_config = ConfigDict(frozen=True)
    kind: str
    data: Data


class ListingData(BaseModel):
    model_config = ConfigDict(frozen=True)
    children: tuple[Thing, ...]


class Listing(BaseModel):
    model_config = ConfigDict(frozen=True)
    kind: str
    data: ListingData


def endpoint(url: str) -> str | None:
    parts = urlsplit(url)
    if parts.hostname not in {"reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com"}:
        return None
    if not re.search(r"/comments/[a-z0-9]+(?:/|$)", parts.path):
        return None
    path = parts.path.rstrip("/").removesuffix(".json") + ".json"
    return urlunsplit((parts.scheme, parts.netloc, path, "raw_json=1&limit=500&depth=10", ""))


def flatten(things: tuple[Thing, ...]) -> tuple[Thing, ...]:
    result = []
    for thing in things:
        result.append(thing)
        if isinstance(thing.data.replies, Listing):
            result.extend(flatten(thing.data.replies.data.children))
    return tuple(result)


def parts(payload: object, extra: tuple[object, ...] = ()) -> tuple[Data, tuple[Thing, ...]]:
    post, comments = TypeAdapter(tuple[Listing, Listing]).validate_python(payload)
    if not post.data.children or post.data.children[0].kind != "t3":
        raise ValueError("Reddit endpoint returned no post")
    more = tuple(Thing.model_validate(t) for t in extra)
    return post.data.children[0].data, flatten(comments.data.children + more)


def pending(payload: object, extra: tuple[object, ...] = ()) -> tuple[str, ...]:
    _, things = parts(payload, extra)
    present = {t.data.id for t in things if t.kind == "t1"}
    return tuple(
        dict.fromkeys(
            c for t in things if t.kind == "more" for c in t.data.children if c not in present
        )
    )


def parse(url: str, payload: object, extra: tuple[object, ...], options: ScrapeOptions) -> Document:
    post, things = parts(payload, extra)
    comments = {t.data.name or "t1_" + t.data.id: t.data for t in things if t.kind == "t1"}
    root = post.name or "t3_" + post.id
    children: dict[str, list[str]] = {}
    for name, comment in comments.items():
        parent = comment.parent_id if comment.parent_id in comments else root
        children.setdefault(parent, []).append(name)
    output = [
        "# " + html.unescape(post.title),
        attribution(post.author, post.score, post.created_utc),
        close_fences(html.unescape(post.selftext)),
    ]
    stack = [(name, 0) for name in reversed(children.get(root, []))]
    seen: set[str] = set()
    while stack:
        name, depth = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        item = comments[name]
        output.append(
            nested_comment(
                attribution(item.author, item.score, item.created_utc),
                close_fences(html.unescape(item.body)),
                depth,
            )
        )
        stack.extend((child, depth + 1) for child in reversed(children.get(name, [])))
    warnings = ("incomplete_comments",) if pending(payload, extra) else ()
    return document(url, html.unescape(post.title), "\n\n".join(output), options, warnings)


def explain_block(result: Document) -> Document:
    """Add application-credential guidance to a blocked public Reddit page."""
    host = (urlsplit(result.url).hostname or "").removeprefix("www.")
    if (
        result.status != "blocked"
        or result.block is None
        or host not in {"reddit.com", "old.reddit.com"}
    ):
        return result
    return result.model_copy(
        update={
            "block": result.block.model_copy(
                update={
                    "suggestion": "For public Reddit threads, configure "
                    "[adapters.reddit] client_id and client_secret for your own "
                    "application, or open the page in your browser."
                }
            )
        }
    )
