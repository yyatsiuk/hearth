"""Which blocked results name `hearth unlock`, and what they say."""

from datetime import UTC, datetime

import pytest

from hearth.engine.checks import passable, stale_pass, with_unlock_hint
from hearth.models import BlockInfo, Document, Status

URL = "https://example.com/a?x=1&y=2"


def result(status: Status, kind: str) -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status=status,
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind=kind, evidence="evidence", suggestion="Original advice."),
    )


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        ("blocked", "cloudflare_challenge"),
        ("blocked", "datadome"),
        ("blocked", "perimeterx"),
        ("blocked", "waf_generic"),
        ("consent_wall", "consent_required"),
    ],
)
def test_checks_a_person_can_pass_name_the_exact_command(status: Status, kind: str) -> None:
    hinted = with_unlock_hint(result(status, kind), URL)
    assert passable(hinted)
    assert hinted.block is not None
    assert "run `hearth unlock 'https://example.com/a?x=1&y=2'`" in hinted.block.suggestion
    assert hinted.block.kind == kind and hinted.block.evidence == "evidence"
    assert len(hinted.block.suggestion) < 200  # an agent reads it every time


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        ("blocked", "http_403"),
        ("blocked", "http_429"),
        ("blocked", "rate_limited"),
        ("blocked", "akamai"),
        ("login_wall", "login_required"),
        ("not_found", "http_404"),
        ("error", "timeout"),
    ],
)
def test_other_failures_keep_their_advice(status: Status, kind: str) -> None:
    original = result(status, kind)
    assert not passable(original)
    assert with_unlock_hint(original, URL) == original


def test_a_stale_pass_says_it_expired_and_is_not_hinted_twice() -> None:
    stale = stale_pass(result("blocked", "cloudflare_challenge"), URL, "example.com")
    assert stale.block is not None
    assert "pass for example.com expired and was removed" in stale.block.suggestion
    assert "no longer passes it" in stale.block.evidence
    assert with_unlock_hint(stale, URL) == stale
