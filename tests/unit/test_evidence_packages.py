"""A question about a package's version leads with the package it names, not a lookalike."""

from hearth.answers.evidence.compose import render
from hearth.answers.evidence.names import LOOKALIKE, standings
from hearth.models import SearchResponse, SearchResult
from tests.support.fake_engine import page


def _registry(url: str, name: str, version: str) -> SearchResult:
    return SearchResult(title=f"{name} · PyPI", url=url)


def _read(url: str, name: str, version: str, readme: str = ""):  # type: ignore[no-untyped-def]
    text = f"# {name}\n\nLatest version: {version}\n\n{readme}"
    return page(url, text=text).model_copy(update={"tier": "adapter", "title": f"{name} · PyPI"})


def test_a_lookalike_package_whose_name_holds_the_questions_other_words_comes_after() -> None:
    # Answers eval 2026-11-19: "latest stable version of pydantic" led with stable_pydantic.
    question = "latest stable version of northstar"
    look = "https://pypi.org/project/stable_northstar/"
    real = "https://pypi.org/project/northstar/"
    response = SearchResponse(
        query=question,
        results=(
            _registry(look, "stable_northstar", "0.1.0"),
            _registry(real, "northstar", "4.3.8"),
        ),
    )
    docs = (
        _read(look, "stable_northstar", "0.1.0", "Keeps northstar models stable across versions."),
        _read(real, "northstar", "4.3.8", "Data validation for northstar."),
    )
    reply = render(response, docs, question, 1200)
    assert "4.3.8" in reply
    assert "0.1.0" not in reply or reply.index("4.3.8") < reply.index("0.1.0")


def test_only_a_name_that_extends_the_asked_one_is_a_lookalike() -> None:
    urls = (
        "https://pypi.org/project/torch/",
        "https://github.com/pytorch/pytorch/releases",
        "https://pypi.org/project/torch-geometric/",
        "https://www.npmjs.com/package/@types/torch",
        "https://example.com/torch-news",
    )
    assert standings(urls, "On PyPI, what is the latest version of torch?") == (
        1.0,
        1.0,
        LOOKALIKE,
        LOOKALIKE,
        1.0,
    )
    # A package the question spells out with its separators is the one asked about.
    asked = "current stable nats-server version number"
    urls = ("https://github.com/nats-io/nats-server", "https://pypi.org/project/nats/")
    assert standings(urls, asked) == (1.0, 1.0)
    # A project's own repository often extends the package name; GitHub is left alone.
    urls = ("https://pypi.org/project/redis/", "https://github.com/redis/redis-py/releases")
    assert standings(urls, "On PyPI, what is the latest version of redis?") == (1.0, 1.0)
    # Without a page of the asked package, nothing is demoted.
    lone = ("https://pypi.org/project/stable_northstar/",)
    assert standings(lone, "latest northstar version") == (1.0,)
