"""Which results are a package the question names, and which only look like one."""

from collections.abc import Sequence

from hearth.changes.target import parse_target
from hearth.evidence_query import words

# Standing of a lookalike package's page in a version question: its every offer is weighed
# at this share. Answers eval 2026-11-19: "latest stable version of pydantic" quoted
# stable_pydantic's "Latest version: 0.1.0" first, because its name held the question's
# word "stable" as well as "pydantic".
LOOKALIKE = 0.3


def package_words(url: str) -> tuple[str, ...]:
    """The name of the package or repository a PyPI, npm or GitHub URL is about, as words."""
    try:
        target = parse_target(url)
    except ValueError:
        return ()
    name = target.name.rpartition("/")[2] if target.ecosystem == "github" else target.name
    return tuple(words(name).split())


def _within(part: Sequence[str], whole: Sequence[str]) -> bool:
    n = len(part)
    return bool(n) and any(
        tuple(whole[i : i + n]) == tuple(part) for i in range(len(whole) - n + 1)
    )


def standings(urls: Sequence[str], question: str) -> tuple[float, ...]:
    """Each result's standing: `LOOKALIKE` for a package that extends one the question names.

    A package page whose name the question spells out (separators aside) is the one asked
    about. Another package whose name contains that name and more (stable_pydantic,
    pydantic-ai, @types/react) is a different project, however many of the question's other
    words its name holds. A name that does not contain the asked one (pytorch for torch) is
    left alone: it can be the project's own repository.
    """
    asked = words(question).split()
    names = [package_words(url) for url in urls]
    named = [n for n in names if _within(n, asked)]
    return tuple(
        LOOKALIKE if n and not _within(n, asked) and any(_within(a, n) for a in named) else 1.0
        for n in names
    )
