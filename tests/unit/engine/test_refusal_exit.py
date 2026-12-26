"""A response that is itself the refusal is read at once (docs/DESIGN.md 5, Certain refusals)."""

from datetime import UTC, datetime

import pytest

from hearth.engine.ladder import refusal_exit
from hearth.models import BlockInfo, Document
from tests.support.script_session import answering


class MarkupPage:
    """Answers only the vendor-marker check, and counts how often it was asked."""

    def __init__(self, marked: bool) -> None:
        self.marked = marked
        self.checks = 0
        self.context = answering(self._check)

    def _check(self, script: str) -> bool:
        assert refusal_exit._MARKERS in script, script
        self.checks += 1
        return self.marked


@pytest.mark.parametrize(
    ("status", "headers"),
    [
        (403, {"cf-mitigated": "challenge"}),
        (429, {"cf-mitigated": "Challenge"}),
        (403, {"x-datadome": "protected"}),
        (401, {}),
        (429, {}),
    ],
)
async def test_a_refusal_named_by_its_response_needs_no_look_at_the_page(
    status: int, headers: dict[str, str]
) -> None:
    page = MarkupPage(marked=False)
    assert await refusal_exit.shows_refusal(page, (status, headers))  # type: ignore[arg-type]
    assert page.checks == 0


@pytest.mark.parametrize("marked", [True, False])
async def test_a_bare_403_is_read_at_once_only_with_a_vendor_marker(marked: bool) -> None:
    page = MarkupPage(marked=marked)
    assert await refusal_exit.shows_refusal(page, (403, {})) is marked  # type: ignore[arg-type]
    assert page.checks == 1


@pytest.mark.parametrize(
    "response",
    [None, (200, {"cf-mitigated": "challenge"}), (404, {}), (503, {"x-datadome": "1"})],
)
async def test_other_responses_are_read_the_ordinary_way(
    response: tuple[int, dict[str, str]] | None,
) -> None:
    page = MarkupPage(marked=True)
    assert not await refusal_exit.shows_refusal(page, response)  # type: ignore[arg-type]
    assert page.checks == 0


def _doc(status: str, kind: str | None, http_status: int | None = 403) -> Document:
    return Document(
        url="https://shop.example/item",
        final_url="https://shop.example/item",
        status=status,  # type: ignore[arg-type]
        http_status=http_status,
        block=BlockInfo(kind=kind, evidence="e", suggestion="s") if kind else None,
        fetched_at=datetime.now(UTC),
    )


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        (_doc("blocked", "cloudflare_challenge"), True),
        (_doc("blocked", "datadome"), True),
        (_doc("blocked", "perimeterx"), True),
        (_doc("blocked", "rate_limited", 429), True),
        (_doc("login_wall", "login_required", 401), True),
        # A bare 403 or a human-verification prompt may still change once the page settles.
        (_doc("blocked", "http_403"), False),
        (_doc("blocked", "waf_generic"), False),
        (_doc("login_wall", "login_required", 200), False),
        (_doc("ok", None, 403), False),
    ],
)
def test_only_a_capture_that_names_the_refusal_ends_the_read(
    document: Document, expected: bool
) -> None:
    assert refusal_exit.certain(document) is expected
