"""Unauthenticated GitHub contents and issue/PR discussion APIs."""

import base64
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, TypeAdapter

from hearth.engine.adapters.common import document
from hearth.engine.adapters.readme_html import readme_markdown
from hearth.engine.adapters.source import close_fences, split_front_matter
from hearth.engine.extract.markdown import fence
from hearth.engine.office.notebook import notebook_markdown
from hearth.models import Document, ScrapeOptions


class _User(BaseModel):
    model_config = ConfigDict(frozen=True)
    login: str = "[deleted]"


class _Issue(BaseModel):
    model_config = ConfigDict(frozen=True)
    title: str
    body: str | None = None
    user: _User = _User()
    created_at: str = ""
    comments: int = 0


class _Comment(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: int
    body: str | None = None
    user: _User = _User()
    created_at: str = ""
    submitted_at: str | None = None
    path: str | None = None
    diff_hunk: str | None = None


class _File(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str
    content: str
    encoding: str
    html_url: str | None = None
    path: str | None = None


def target(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    if parts.hostname not in {"github.com", "www.github.com"}:
        return None
    segments = parts.path.strip("/").split("/")
    if len(segments) < 2 or not all(segments[:2]):
        return None
    owner, repo = segments[:2]
    base = f"https://api.github.com/repos/{owner}/{repo}"
    # A repository page also contains files and commit context; a README alone loses them.
    if len(segments) == 2 and parts.fragment.lower() == "readme":
        return "readme", base + "/readme"
    if len(segments) >= 5 and segments[2] == "blob":
        return "blob", f"https://raw.githubusercontent.com/{owner}/{repo}/" + "/".join(segments[3:])
    if len(segments) == 4 and segments[2] in {"issues", "pull"} and segments[3].isdigit():
        return segments[2], base + "/issues/" + segments[3]
    return None


def parse_thread(url: str, payloads: object, options: ScrapeOptions) -> Document:
    if not isinstance(payloads, (list, tuple)) or not payloads:
        raise ValueError("Expected issue and comment payloads")
    issue = _Issue.model_validate(payloads[0])
    output = [
        "# " + issue.title,
        f"**{issue.user.login}** · {issue.created_at}",
        close_fences(issue.body or ""),
    ]
    seen: set[int] = set()
    for payload in payloads[1:]:
        comments = TypeAdapter(tuple[_Comment, ...]).validate_python(payload)
        for comment in comments:
            if comment.id in seen:
                continue
            seen.add(comment.id)
            output.extend(
                [
                    f"## {comment.user.login} · {comment.created_at or comment.submitted_at or ''}",
                    close_fences(comment.body or ""),
                ]
            )
            if comment.path:
                output.append("File: " + comment.path)
            if comment.diff_hunk:
                output.append(fence(comment.diff_hunk, "diff"))
    return document(url, issue.title, "\n\n".join(output), options)


def parse_readme(url: str, payload: object, options: ScrapeOptions) -> Document:
    file = _File.model_validate(payload)
    if file.encoding != "base64":
        raise ValueError("Unsupported GitHub content encoding")
    text = base64.b64decode("".join(file.content.split()), validate=True).decode("utf-8")
    base = file.html_url or url.rstrip("/") + "/blob/HEAD/" + (file.path or file.name)
    text = readme_markdown(text, base, include_images=options.include_images)
    return document(url, file.name, text, options, base_url=base)


def parse_blob(url: str, content: bytes, options: ScrapeOptions) -> Document:
    name = PurePosixPath(urlsplit(url).path).name
    languages = {
        ".py": "python",
        ".js": "javascript",
        ".ts": "typescript",
        ".rs": "rust",
        ".go": "go",
        ".java": "java",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".sh": "bash",
        ".html": "html",
        ".css": "css",
    }
    suffix = PurePosixPath(name).suffix.lower()
    text = content.decode("utf-8")
    if suffix in {".md", ".markdown"}:
        # A Markdown file is a document, like a README. Fenced as source it had no
        # headings of its own, and its outline was the comments in its code blocks.
        metadata, body = split_front_matter(text)
        body = readme_markdown(body, url, include_images=options.include_images)
        front = fence(metadata.rstrip("\n"), "yaml") + "\n\n" if metadata else ""
        return document(url, name, front + body, options)
    if suffix == ".ipynb" and options.mode != "full" and (cells := notebook_markdown(text)):
        return document(url, name, cells, options)
    return document(url, name, fence(text, languages.get(suffix, "")), options)
