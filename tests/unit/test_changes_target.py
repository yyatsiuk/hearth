"""`changes` targets name their ecosystem; a bare name is refused with the accepted forms."""

from datetime import date

import pytest

from hearth.changes.models import Target
from hearth.changes.target import check_max_chars, default_since, parse_since, parse_target


@pytest.mark.parametrize(
    ("text", "ecosystem", "name"),
    [
        ("pypi:fastapi", "pypi", "fastapi"),
        ("PyPI: Django ", "pypi", "Django"),
        ("npm:react", "npm", "react"),
        ("npm:@playwright/test", "npm", "@playwright/test"),
        ("github:fastapi/fastapi", "github", "fastapi/fastapi"),
        ("github:owner/repo.git", "github", "owner/repo"),
        ("https://pypi.org/project/fastapi/", "pypi", "fastapi"),
        ("https://pypi.org/project/fastapi/0.115.0/", "pypi", "fastapi"),
        ("https://www.npmjs.com/package/react", "npm", "react"),
        ("https://www.npmjs.com/package/@playwright/test", "npm", "@playwright/test"),
        ("https://www.npmjs.com/package/%40playwright/test/v/1.49.0", "npm", "@playwright/test"),
        ("https://github.com/fastapi/fastapi", "github", "fastapi/fastapi"),
        ("https://github.com/vitejs/vite/releases/tag/v8.0.0", "github", "vitejs/vite"),
    ],
)
def test_accepted_forms(text: str, ecosystem: str, name: str) -> None:
    assert parse_target(text) == Target(ecosystem=ecosystem, name=name)  # type: ignore[arg-type]


def test_a_bare_name_is_refused_with_every_accepted_form() -> None:
    with pytest.raises(ValueError, match="Name the ecosystem") as raised:
        parse_target("fastapi")
    message = str(raised.value)
    for form in ("pypi:", "npm:", "github:", "https://pypi.org/project/", "npmjs.com/package/"):
        assert form in message


@pytest.mark.parametrize(
    "text",
    [
        "cargo:serde",
        "pypi:",
        "npm:not a name",
        "github:only-owner",
        "github:owner/repo/extra",
        "https://example.com/project/fastapi",
        "https://pypi.org/search/?q=fastapi",
    ],
)
def test_other_targets_are_refused(text: str) -> None:
    with pytest.raises(ValueError, match="Accepted"):
        parse_target(text)


def test_since_defaults_to_twelve_months_and_refuses_the_future() -> None:
    today = date(2026, 11, 18)
    assert parse_since(None, today) == date(2025, 11, 18)
    assert parse_since("2024-02-29", today) == date(2024, 2, 29)
    assert default_since(date(2028, 2, 29)) == date(2027, 2, 28)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        parse_since("last year", today)
    with pytest.raises(ValueError, match="after today"):
        parse_since("2026-11-19", today)


def test_max_chars_range() -> None:
    assert check_max_chars(1500) == 1500 and check_max_chars(30_000) == 30_000
    for value in (1499, 30_001):
        with pytest.raises(ValueError, match="between"):
            check_max_chars(value)
