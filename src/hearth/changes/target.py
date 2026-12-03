"""Parse what a caller names into a registry package or a GitHub repository."""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import unquote, urlsplit

from hearth.changes.models import Target
from hearth.engine.urls import with_https
from hearth.tools.caller import arg

ACCEPTED_FORMS = (
    "pypi:<name> (pypi:fastapi), npm:<name> (npm:react, npm:@playwright/test), "
    "github:<owner>/<repo> (github:fastapi/fastapi), or the URL of a PyPI project page "
    "(https://pypi.org/project/fastapi/), an npm package page "
    "(https://www.npmjs.com/package/react) or a GitHub repository "
    "(https://github.com/fastapi/fastapi)"
)
# PEP 508 project names; npm names (lower case in new packages, scoped with @scope/).
_PYPI = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_NPM = re.compile(r"(?:@[A-Za-z0-9~][\w.~-]*/)?[A-Za-z0-9~][\w.~-]*")
_GITHUB_PART = re.compile(r"[A-Za-z0-9_.-]+")
MIN_MAX_CHARS, DEFAULT_MAX_CHARS, MAX_MAX_CHARS = 1500, 6000, 30_000


def parse_target(text: str) -> Target:
    """A target from `ecosystem:name` or a project URL; anything else is refused."""
    value = with_https(text.strip())
    if value.lower().startswith(("http://", "https://")):
        return _from_url(value)
    prefix, separator, name = value.partition(":")
    if not separator:
        raise ValueError(
            f"Name the ecosystem; {value!r} could be a package in several registries. "
            f"Accepted: {ACCEPTED_FORMS}."
        )
    return _named(prefix.strip().lower(), name.strip())


def _named(ecosystem: str, name: str) -> Target:
    if ecosystem == "pypi" and _PYPI.fullmatch(name):
        return Target(ecosystem="pypi", name=name)
    if ecosystem == "npm" and _NPM.fullmatch(name):
        return Target(ecosystem="npm", name=name)
    if ecosystem == "github":
        owner, _, repo = name.partition("/")
        repo = repo.removesuffix(".git")
        if _GITHUB_PART.fullmatch(owner) and _GITHUB_PART.fullmatch(repo):
            return Target(ecosystem="github", name=f"{owner}/{repo}")
    raise ValueError(
        f"Not a package or repository: {ecosystem}:{name}. Accepted: {ACCEPTED_FORMS}."
    )


def _from_url(url: str) -> Target:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    segments = [unquote(s) for s in parts.path.split("/") if s]
    if host in {"pypi.org", "www.pypi.org"} and len(segments) >= 2 and segments[0] == "project":
        return _named("pypi", segments[1])
    if host in {"npmjs.com", "www.npmjs.com"} and len(segments) >= 2 and segments[0] == "package":
        scoped = segments[1].startswith("@") and len(segments) >= 3
        return _named("npm", "/".join(segments[1:3]) if scoped else segments[1])
    if host in {"github.com", "www.github.com"} and len(segments) >= 2:
        return _named("github", "/".join(segments[:2]))
    raise ValueError(f"Not a package or repository URL: {url}. Accepted: {ACCEPTED_FORMS}.")


def default_since(today: date) -> date:
    """Twelve months before today; 29 February falls back to the 28th."""
    try:
        return today.replace(year=today.year - 1)
    except ValueError:
        return today.replace(year=today.year - 1, day=28)


def parse_since(text: str | None, today: date) -> date:
    if text is None or not text.strip():
        return default_since(today)
    try:
        since = date.fromisoformat(text.strip())
    except ValueError as exc:
        raise ValueError(f"{arg('since')} must be a date as YYYY-MM-DD, not {text!r}") from exc
    if since > today:
        raise ValueError(f"{arg('since')} ({since}) is after today ({today})")
    return since


def check_max_chars(value: int) -> int:
    if not MIN_MAX_CHARS <= value <= MAX_MAX_CHARS:
        raise ValueError(
            f"{arg('max_chars')} must be between {MIN_MAX_CHARS:,} and {MAX_MAX_CHARS:,}, "
            f"not {value:,}"
        )
    return value
