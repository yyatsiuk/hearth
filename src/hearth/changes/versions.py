"""Version strings and release tags: split, compare, classify; pure functions."""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from packaging.version import InvalidVersion, Version

ReleaseKind = Literal["major", "minor", "patch", "prerelease"]

# A tag is a version after a boundary: `1.2.3`, `v1.2.3`, `vite@1.2.3`, `pkg-v1.2.3`.
_TAG = re.compile(r"(?:^|[@/_\s-])[vV]?(\d[\w.+-]*)$")
_PLAIN_NUMERIC = re.compile(r"([vV]?)(\d+(?:\.\d+)+)")
_PRE_WORDS = re.compile(
    r"(?:^|[.\-+_])(?:a|b|c|rc|alpha|beta|pre|preview|dev|canary|next|nightly|insiders?|"
    r"experimental|snapshot)(?:[.\-_]?\d+)?(?=$|[.\-+_])",
    re.I,
)


def split_tag(tag: str) -> tuple[str, str] | None:
    """(prefix, version) of a tag, such as ("create-vite", "9.3.4"); None for other tags."""
    # Some projects use a release marker instead of a package name (release_v3.12, rel_2_1_0).
    if release := re.fullmatch(r"(?:release|rel)[-_][vV]?(\d[\w.+-]*)", tag.strip(), re.I):
        return "", re.sub(r"(?<=\d)_(?=\d)", ".", release[1])
    match = _TAG.search(tag.strip())
    if match is None:
        return None
    return tag.strip()[: match.start()].rstrip("@/_- \t"), match[1]


def looks_prerelease(tag: str) -> bool:
    split = split_tag(tag)
    version = split[1] if split else tag
    # Semantic versions mark pre-releases with a hyphen; PEP 440 with a, b, rc or dev.
    if re.match(r"\d+(?:\.\d+)*-", version):
        return True
    return bool(_PRE_WORDS.search(re.sub(r"^\d+(?:\.\d+)*", "", version)))


def tag_version(tag: str, package: str | None, *, pypi: bool = True) -> str | None:
    """The version a tag names for `package`; None when it belongs to a sibling package.

    A monorepo tags other packages as `name@1.2.3` (vite's `create-vite@9.3.4`); a tag
    without a prefix, or with the package's own name, belongs to the package.
    """
    split = split_tag(tag)
    if split is None:
        return None
    prefix, version = split
    if not prefix or package is None:
        return version
    names = {package, package.rsplit("/", 1)[-1]}
    if pypi:
        return version if _normal(prefix) in {_normal(name) for name in names} else None
    return version if prefix in names else None


def ordered_version(tag: str) -> tuple[str, Version] | None:
    """Keep a monorepo tag's namespace when comparing its numeric versions."""
    prefix, text = split_tag(tag) or ("", tag)
    try:
        return prefix, Version(text)
    except InvalidVersion:
        # npm permits arbitrary prerelease labels. For a stable predecessor, every
        # prerelease of X.Y.Z is below X.Y.Z and above the previous numeric release.
        if "-" in text:
            try:
                return prefix, Version(text.partition("-")[0] + ".dev0")
            except InvalidVersion:
                pass
        return None


def order_within_lines[T](items: Sequence[T], version_of: Callable[[T], str]) -> list[T]:
    """Keep the timeline's slots for each line, ordering stable releases within its slots."""
    keys = [ordered_version(version_of(item)) for item in items]
    groups: dict[tuple[str, int, int, int], list[tuple[Version, T]]] = defaultdict(list)
    lines = []
    for item, key in zip(items, keys, strict=True):
        line = None
        if key and not key[1].is_prerelease:
            prefix, version = key
            line = (prefix, version.epoch, version.major, version.minor)
            groups[line].append((version, item))
        lines.append(line)
    ordered = {
        line: deque(item for _, item in sorted(group, key=lambda pair: pair[0], reverse=True))
        for line, group in groups.items()
    }
    return [
        ordered[line].popleft() if line else item for item, line in zip(items, lines, strict=True)
    ]


def _normal(name: str) -> str:
    # PEP 503 spelling, so `pydantic_core-v2.1.0` names the package pydantic-core.
    return re.sub(r"[-_.]+", "-", name.lower())


def same_version(left: str, right: str) -> bool:
    if left == right:
        return True
    try:
        # PEP 440 equality: a `v2.0.0-rc.1` tag names the release `2.0.0rc1`.
        return Version(left) == Version(right)
    except InvalidVersion:
        return False


def numbers(version: str) -> tuple[int, ...]:
    split = split_tag(version)
    text = split[1] if split else version
    match = re.match(r"\d+(?:\.\d+)*", text)
    return tuple(int(part) for part in match[0].split(".")) if match else ()


def base_numbers(version: str) -> tuple[int, ...]:
    """Numeric core with trailing zeros stripped: `2.0.0-rc.1` and `2.0` both give `(2,)`."""
    parts = list(numbers(version))
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_prerelease(version: str, flag: bool = False) -> bool:
    return flag or looks_prerelease(version)


def release_kind(version: str, prerelease: bool = False) -> ReleaseKind:
    """Major (`X.0.0`), minor (`X.Y.0`), patch (`X.Y.Z`), or pre-release."""
    if is_prerelease(version, prerelease):
        return "prerelease"
    parts = numbers(version)
    if not parts:
        return "patch"
    if parts[0] > 0 and all(n == 0 for n in parts[1:]):
        return "major"
    if len(parts) >= 2 and all(n == 0 for n in parts[2:]):
        return "minor"
    return "patch"


def parse_numeric(version: str) -> tuple[str, tuple[int, ...]] | None:
    """(prefix, dotted numbers) for a plain numeric release (`v1.2.3`, `8.3.1`), else None."""
    match = _PLAIN_NUMERIC.fullmatch(version.strip())
    if match is None:
        return None
    return match[1], tuple(int(part) for part in match[2].split("."))


def drop_superseded[T](
    items: Sequence[T], version_of: Callable[[T], str], pre_of: Callable[[T], bool]
) -> tuple[list[T], int]:
    """Drop pre-releases whose final release is in the same range; return (kept, dropped)."""
    finals = {
        base
        for item in items
        if not is_prerelease(version_of(item), pre_of(item))
        and (base := base_numbers(version_of(item)))
    }
    kept = [
        item
        for item in items
        if not (
            is_prerelease(version_of(item), pre_of(item))
            and base_numbers(version_of(item)) in finals
        )
    ]
    return kept, len(items) - len(kept)


def is_patch(version: str) -> bool:
    """1.2.3 is a patch; 1.2.0, 1.2 and 2.0.0 are minor or major releases."""
    return any(numbers(version)[2:])


def release_groups(
    kinds: Mapping[int, ReleaseKind],
) -> tuple[int, list[int], list[int], list[int], list[int]]:
    """Priorities shared by the note allocator and its optional file reads; newest first in."""
    newest = next((i for i in kinds if kinds[i] != "prerelease"), next(iter(kinds)))
    groups: dict[ReleaseKind, list[int]] = {"major": [], "minor": [], "patch": [], "prerelease": []}
    for i, kind in kinds.items():
        if i != newest:
            groups[kind].append(i)
    return newest, groups["major"], groups["minor"], groups["patch"], groups["prerelease"]
