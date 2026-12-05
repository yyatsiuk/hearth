"""Stack Exchange API 2.3, withbody filter and separately paginated answers."""

import html
import re
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from hearth.engine.adapters.common import attribution, document
from hearth.engine.html import html_markdown
from hearth.models import Document, ScrapeOptions


class Owner(BaseModel):
    model_config = ConfigDict(frozen=True)
    display_name: str = "[deleted]"


class Entry(BaseModel):
    model_config = ConfigDict(frozen=True)
    body: str
    question_id: int | None = None
    answer_id: int | None = None
    comment_id: int | None = None
    post_id: int | None = None
    title: str | None = None
    score: int = 0
    is_accepted: bool = False
    owner: Owner = Owner()
    creation_date: float | None = None


class Envelope(BaseModel):
    model_config = ConfigDict(frozen=True)
    items: tuple[Entry, ...]
    has_more: bool
    backoff: int = 0
    quota_remaining: int | None = None


CommentEnvelope = Envelope


def question(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").removeprefix("www.")
    match = re.match(r"^/(?:questions|q)/(\d+)(?:/|$)", parts.path)
    sites = {
        "stackoverflow.com": "stackoverflow",
        "superuser.com": "superuser",
        "serverfault.com": "serverfault",
        "askubuntu.com": "askubuntu",
        "mathoverflow.net": "mathoverflow",
        "stackapps.com": "stackapps",
    }
    site = sites.get(host)
    if host.endswith(".stackexchange.com"):
        site = host.removesuffix(".stackexchange.com")
    if host.endswith(".stackoverflow.com"):
        site = host.removesuffix(".com")
    return (site, match[1]) if site and match else None


def _comments(post: Entry, comments: tuple[Entry, ...], url: str) -> list[str]:
    identifier = post.answer_id or post.question_id
    selected = sorted(
        (entry for entry in comments if identifier is not None and entry.post_id == identifier),
        key=lambda entry: entry.score,
        reverse=True,
    )[:10]
    return [
        "- "
        + attribution(entry.owner.display_name, entry.score, entry.creation_date)
        + "\n  "
        + html_markdown(entry.body, url).replace("\n", "\n  ")
        for entry in selected
    ]


def parse(url: str, payloads: object, options: ScrapeOptions) -> Document:
    if not isinstance(payloads, (tuple, list)) or not payloads:
        raise ValueError("Expected question and answer payloads")
    envelopes = tuple(Envelope.model_validate(p) for p in payloads)
    if not envelopes[0].items or not envelopes[0].items[0].title:
        raise ValueError("Question endpoint returned no question")
    item = envelopes[0].items[0]
    title = html.unescape(item.title or "")
    comments = tuple(
        entry
        for envelope in envelopes[1:]
        for entry in envelope.items
        if entry.comment_id is not None
    )
    sections = [
        "# " + title,
        attribution(item.owner.display_name, item.score, item.creation_date),
        html_markdown(item.body, url),
        *_comments(item, comments, url),
    ]
    answers = sorted(
        (a for envelope in envelopes[1:] for a in envelope.items if a.comment_id is None),
        key=lambda a: a.score,
        reverse=True,
    )
    for answer in answers:
        label = "Accepted answer" if answer.is_accepted else "Answer"
        sections.extend(
            [
                "## " + label,
                attribution(answer.owner.display_name, answer.score, answer.creation_date),
                html_markdown(answer.body, url),
                *_comments(answer, comments, url),
            ]
        )
    return document(url, title, "\n\n".join(sections), options, created=item.creation_date)
