"""Recognise a release that only directs the reader to a repository changelog."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import SplitResult, quote, unquote, urlsplit

# Match the whole note. Arbitrary prose, list entries or substantive link labels are notes.
_NAME = r"(?:change[-_ ]?log|changes|history|news|release[-_ ]?notes)"
_FILENAME = _NAME + r"(?:[-_]v?\d+(?:\.\d+)+)?(?:\.(?:md|markdown|rst|txt))?"
_FILE = re.compile(_FILENAME, re.I)
# Kubernetes releases precede the changelog link with the announcement list and a
# binary-download pointer. Match the complete referral, never skip arbitrary prose.
_ANNOUNCE = re.compile(r"^See \[[\w.+-]*announce(?:ments)?@?\]\(https://[^()\s]+\)\.\s+", re.I)
_DOWNLOADS = re.compile(r"(?:Additional )?binary downloads are linked in the ", re.I)
_POINTER = re.compile(
    r"(?:#{1,6} (?:change\s?log|release notes)\s*\n+)?"
    r"(?:[-*] )?(?:for (?:more |full )?details,? )?"
    r"(?:(?:please )?(?:see|refer to|read|check out|view) (?:the )?(?:full )?)?"
    r"(?:(?:\*\*)?(?:full )?(?:changelog|release notes)(?:\*\*)?:\s*)?"
    rf"(?:\[(?:(?:the |full )?(?:[\w./-]+/)?{_FILENAME}|here)\]"
    r"\(([^()\s]+)\)"
    r"|<(https://[^<>\s]+)>|(https://[^\s]+?))"
    r"(?: for (?:more |full |all |the full |a full |a complete )?"
    r"(?:details|changes|release notes|list of changes))?[.!]?",
    re.I,
)
_SEGMENT = re.compile(r"[\w.@+ -]+", re.ASCII)
_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.+)")
# Possessive groups: `(?:\.\d+)+` and `[\w.+-]*` overlap, so backtracking was quadratic on a long
# "1.1.1.1...!" heading (50 KB took 12.7 s). The lookahead's characters are outside both classes,
# so giving characters back never produced a match; the possessive form matches the same text.
_VERSION = re.compile(r"(?:(?:release|version)\s+)?\[?v?(\d+(?:\.\d+)++[\w.+-]*+)(?=\]|\s|$)", re.I)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


@dataclass(frozen=True, slots=True)
class Changelog:
    repo: str
    ref: str
    path: str

    @property
    def address(self) -> str:
        return f"https://github.com/{self.repo}/blob/{quote(self.ref)}/{quote(self.path)}"

    @property
    def raw(self) -> str:
        return f"https://raw.githubusercontent.com/{self.repo}/{quote(self.ref)}/{quote(self.path)}"


def pointer(notes: str, repo: str, tag: str) -> Changelog | None:
    note = _ANNOUNCE.sub("", notes.strip(), count=1)
    if downloads := _DOWNLOADS.match(note):
        # Follow a single file only. A second referral must agree with the first.
        first, _, rest = note[downloads.end() :].partition("\n")
        file = _pointer_file(first.strip(), repo, tag)
        if rest.strip() and _pointer_file(rest.strip(), repo, tag) != file:
            return None
        return file
    return _pointer_file(note, repo, tag)


def _pointer_file(note: str, repo: str, tag: str) -> Changelog | None:
    match = _POINTER.fullmatch(note)
    if not match:
        return None
    url = next(value for value in match.groups() if value)
    if url.startswith("/") and not url.startswith("//"):
        url = "https://github.com" + url
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.query not in {"", "plain=1", "raw=1", "raw=true"}:
        return None
    destination = _destination(parts, repo, tag)
    if destination is None:
        return None
    ref, path = destination
    if not _FILE.fullmatch(path.rsplit("/", 1)[-1]) or not all(
        _SEGMENT.fullmatch(s) and s not in {".", ".."} for s in f"{repo}/{ref}/{path}".split("/")
    ):
        return None
    return Changelog(repo, ref, path)


def _destination(parts: SplitResult, repo: str, tag: str) -> tuple[str, str] | None:
    path = unquote(parts.path)
    if not parts.scheme and not parts.netloc:
        return tag, path.removeprefix("./")
    if parts.scheme != "https":
        return None
    segments = path.removeprefix("/").split("/")
    if "/".join(segments[:2]).lower() != repo.lower():
        return None
    segments = segments[2:]
    if parts.netloc.lower() == "github.com" and segments[:1] in (["blob"], ["raw"]):
        segments = segments[1:]
    elif parts.netloc.lower() != "raw.githubusercontent.com":
        return None
    if segments[:2] in (["refs", "heads"], ["refs", "tags"]):
        segments = segments[2:]
    ref, _, path = "/".join(segments).partition("/")
    return ref, path


_LIST_OR_QUOTE = re.compile(r"(?:[-*+]|\d+[.)])\s|>")
_UNDERLINE = re.compile(r"(={2,}|-{2,}|~{2,}|\^{2,})[ \t]*")


def _headings(text: str) -> Iterator[tuple[int, str]]:
    """Markdown ATX and underlined Markdown/RST titles. Code examples stay opaque."""
    lines = text.splitlines()
    fence = ""
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if marker := _FENCE.fullmatch(line):
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
        elif not fence:
            if heading := _HEADING.fullmatch(line):
                yield len(heading[1]), line
                continue
            if (
                line
                and not line[0].isspace()
                and i < len(lines)
                and _UNDERLINE.fullmatch(lines[i])
                and not _LIST_OR_QUOTE.match(line)
            ):
                level = "=-~^".index(lines[i][0]) + 1
                i += 1
                yield level, "#" * level + " " + line
                continue
        yield 0, line


def sections(text: str) -> dict[str, str]:
    """Index whole version tokens. A different version always ends the current section,
    even in changelogs that give patches deeper headings than major releases.
    """
    found: dict[str, str] = {}
    body: list[str] = []
    version = ""
    level = 0
    for depth, line in _headings(text):
        title = line.lstrip().lstrip("#").strip() if depth else ""
        other = _VERSION.match(title)
        if version and (other or 0 < depth <= level):
            found.setdefault(version, "\n".join(body).strip())
            version = ""
            body.clear()
        if other:
            version, level = other[1], depth
        elif version:
            body.append(line)
    if version:
        found.setdefault(version, "\n".join(body).strip())
    return found
