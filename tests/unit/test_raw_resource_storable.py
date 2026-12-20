"""Which responses a cache may keep: only `no-store` forbids it (RFC 9111 section 5.2.2.5)."""

from datetime import UTC, datetime

import pytest

from hearth.raw_resource import RawResource, cache_directives


def response(**headers: str) -> RawResource:
    return RawResource(
        "https://example.org/a.txt",
        "https://example.org/a.txt",
        200,
        headers,
        b"x",
        datetime.now(UTC),
    )


@pytest.mark.parametrize(
    "value",
    ["no-store", "NO-STORE", "No-Store, max-age=600", "max-age=0 , no-store", "private,no-store,"],
)
def test_no_store_in_any_spelling_forbids_keeping_the_response(value: str) -> None:
    assert not response(**{"Cache-Control": value}).storable


@pytest.mark.parametrize(
    "value",
    [
        "",
        "max-age=60",
        "private",
        "no-cache",
        "max-age=0, must-revalidate",
        # An argument can name or hold another directive without being it.
        'no-cache="no-store"',
        'private="x, no-store", max-age=5',
    ],
)
def test_the_other_directives_leave_a_response_storable(value: str) -> None:
    assert response(**{"cache-control": value}).storable


def test_a_response_without_the_header_is_storable() -> None:
    assert response().storable
    assert response(pragma="no-cache").storable  # Pragma is a request header (RFC 9111 5.4)


def test_directives_are_the_lower_cased_names() -> None:
    assert cache_directives('Max-Age=5, NO-CACHE="a, b", Private') == {
        "max-age",
        "no-cache",
        "private",
    }
