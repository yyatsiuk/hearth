"""The project's own release record for a plain "current / latest stable version" question.

docs/DESIGN.md section 10, Publisher records named by the question. "Kubernetes Gateway API
current stable version" was answered from a February blog post naming v1.5 while the
project's releases showed v1.7.0 (research run, 2026-11-26). A record is named only when
the question names the project unambiguously: a package on PyPI or npm (the registries'
own latest-release addresses, read by `engine/adapters/registries.py`), or a GitHub
`owner/repo` (GitHub's latest-release record). No mapping from a project's name to its
repository exists in the code, so "Kubernetes Gateway API" alone names nothing.
"""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import quote

from hearth.publisher_record import Record

_LATEST = re.compile(
    r"\b(?:current|latest|newest|most recent)\s+(?:stable\s+)?(?:version|release)s?\b"
    r"|\b(?:stable\s+)?(?:version|release)\s+(?:is\s+)?(?:current|latest)\b",
    re.I,
)
_PYPI_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_NPM_NAME = r"(?:@[a-z0-9~][\w.~-]*/)?[a-z0-9~][\w.~-]*"
_REGISTRY = {
    "pypi": (
        re.compile(r"\bpypi:(" + _PYPI_NAME + r")", re.I),
        re.compile(r"\bPyPI\s+(?:package|project)\s+(" + _PYPI_NAME + r")", re.I),
        re.compile(r"\b(" + _PYPI_NAME + r")\s+(?:package\s+)?(?:on|in|from)\s+PyPI\b", re.I),
    ),
    "npm": (
        re.compile(r"\bnpm:(" + _NPM_NAME + r")"),
        re.compile(r"\bnpm\s+package\s+(" + _NPM_NAME + r")", re.I),
        re.compile(r"(" + _NPM_NAME + r")\s+(?:package\s+)?(?:on|in|from)\s+npm\b", re.I),
    ),
}
_NOT_NAMES = frozenset({"the", "a", "an", "package", "project", "version", "release", "latest"})
_REPO = r"([A-Za-z0-9][\w-]{0,38})/([\w.-]{1,100})"
_NOT_REPOS = frozenset({"and", "or", "either", "tcp", "ip", "input", "output", "i", "o"})
_GITHUB = (
    re.compile(r"(?:github\.com/|github:|\bGitHub\b[^/?]{0,40}?\b)" + _REPO),
    re.compile(r"\b" + _REPO + r"\s+(?:on|from|in)\s+GitHub\b"),
)


def releases(question: str, _today: date) -> tuple[Record, ...]:
    """A package registry's or GitHub's latest-release record for the project the question
    names; nothing for "version" in another sense or a project named only in words."""
    if not _LATEST.search(question):
        return ()
    match = next((m for p in _GITHUB if (m := p.search(question))), None)
    # "and/or", "TCP/IP" near the word GitHub are not repositories.
    if match and not {match[1].casefold(), match[2].casefold()} & _NOT_REPOS:
        owner, repo = match[1], match[2].removesuffix(".git").rstrip(".")
        url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        return (Record(url, f"GitHub's own latest release record · {owner}/{repo}"),)
    for ecosystem, patterns in _REGISTRY.items():
        for pattern in patterns:
            match = pattern.search(question)
            if match and match[1].casefold() not in _NOT_NAMES:
                return (_registry(ecosystem, match[1]),)
    return ()


def _registry(ecosystem: str, name: str) -> Record:
    if ecosystem == "pypi":
        return Record(f"https://pypi.org/pypi/{name}/json", f"PyPI's own release record · {name}")
    url = "https://registry.npmjs.org/" + quote(name, safe="@") + "/latest"
    return Record(url, f"npm's own release record · {name}")
