"""Version strings and release tags: split, compare, classify; pure functions."""

from __future__ import annotations

import re

from packaging.version import InvalidVersion, Version

# A tag is a version after a boundary: `1.2.3`, `v1.2.3`, `vite@1.2.3`, `pkg-v1.2.3`.
_TAG = re.compile(r"(?:^|[@/_\s-])[vV]?(\d[\w.+-]*)$")
_PRE_WORDS = re.compile(
    r"(?:^|[.\-+_])(?:a|b|c|rc|alpha|beta|pre|preview|dev|canary|next|nightly|insiders?|"
    r"experimental|snapshot)(?:[.\-_]?\d+)?(?=$|[.\-+_])",
    re.I,
)


def split_tag(tag: str) -> tuple[str, str] | None:
    """(prefix, version) of a tag, such as ("create-vite", "9.3.4"); None for other tags."""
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


def tag_version(tag: str, package: str | None) -> str | None:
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
    names = {_normal(package), _normal(package.rsplit("/", 1)[-1])}
    return version if _normal(prefix) in names else None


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


def is_patch(version: str) -> bool:
    """1.2.3 is a patch; 1.2.0, 1.2 and 2.0.0 are minor or major releases."""
    return any(numbers(version)[2:])
