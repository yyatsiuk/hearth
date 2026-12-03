"""Which results are a package the question names, and which only look like one."""

from collections.abc import Sequence

from hearth.answers.evidence.query import words
from hearth.changes.target import parse_target

# Standing of a lookalike package's page in a version question: its every offer is weighed
# at this share. Answers eval 2026-11-19: "latest stable version of pydantic" quoted
# stable_pydantic's "Latest version: 0.1.0" first, because its name held the question's
# word "stable" as well as "pydantic". At 0.3 it still came last in a reply with room to
# spare (2,000 and 4,000 characters, the changelog unread); at 0.1 it no longer did. The
# stored general, site and fresh scorer sets gave the same counts at 0.3, 0.1 and without.
LOOKALIKE = 0.1


def package_words(url: str) -> tuple[bool, tuple[str, ...]]:
    """Whether a URL is a registry page (PyPI, npm) rather than a GitHub repository, and the
    name of the package or repository it is about, as words; no words for any other URL."""
    try:
        target = parse_target(url)
    except ValueError:
        return False, ()
    name = target.name.rpartition("/")[2] if target.ecosystem == "github" else target.name
    return target.ecosystem != "github", tuple(words(name).split())


def _within(part: Sequence[str], whole: Sequence[str]) -> bool:
    n = len(part)
    return bool(n) and any(
        tuple(whole[i : i + n]) == tuple(part) for i in range(len(whole) - n + 1)
    )


def standings(urls: Sequence[str], question: str) -> tuple[float, ...]:
    """Each result's standing: `LOOKALIKE` for a registry package that extends one the
    question names.

    A PyPI, npm or GitHub page whose name the question spells out (separators aside) is the
    one asked about. A registry package whose name contains that name and more
    (stable_pydantic, pydantic-ai, @types/react) is a different package, however many of
    the question's other words its name holds. A name that does not contain the asked one
    (pytorch for torch) is left alone, and so is every GitHub repository: a project's own
    repository often extends the package name (redis/redis-py, openai/openai-python).
    """
    asked = words(question).split()
    names = [package_words(url) for url in urls]
    named = [n for _, n in names if _within(n, asked)]
    return tuple(
        LOOKALIKE
        if registry and n and not _within(n, asked) and any(_within(a, n) for a in named)
        else 1.0
        for registry, n in names
    )
