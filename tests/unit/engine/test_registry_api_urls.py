"""A registry's own API address for a package reads as the package page does: version first.

Answers eval 2026-11-19: for "latest version of torch on PyPI" the agent scraped
https://pypi.org/pypi/torch/json, which was rendered as raw JSON; the first 30,000 of its
895,757 characters hold no version, so the agent asked `changes` next (7 of 30 runs).
"""

import pytest

from hearth.engine.adapters import registries


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://pypi.org/pypi/torch/json", ("pypi", "https://pypi.org/pypi/torch/json")),
        (
            "https://pypi.org/pypi/Typing_Extensions/json/",
            ("pypi", "https://pypi.org/pypi/Typing_Extensions/json"),
        ),
        ("https://registry.npmjs.org/axios", ("npm", "https://registry.npmjs.org/axios")),
        ("https://registry.npmjs.org/axios/latest", ("npm", "https://registry.npmjs.org/axios")),
        (
            "https://registry.npmjs.org/@scope/name",
            ("npm", "https://registry.npmjs.org/%40scope%2Fname"),
        ),
        (
            "https://registry.npmjs.org/@scope%2Fname",
            ("npm", "https://registry.npmjs.org/%40scope%2Fname"),
        ),
    ],
)
def test_a_registry_api_address_of_a_package_takes_the_registry_adapter(
    url: str, expected: tuple[str, str]
) -> None:
    assert registries.target(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        # One version's metadata (library sync reads these) stays as it is.
        "https://pypi.org/pypi/torch/2.15.0/json",
        "https://registry.npmjs.org/react/19.0.0",
        "https://registry.npmjs.org/-/v1/search?text=react",
        "https://registry.npmjs.org/",
        "https://pypi.org/simple/torch/",
    ],
)
def test_other_registry_api_addresses_are_read_as_they_are(url: str) -> None:
    assert registries.target(url) is None
