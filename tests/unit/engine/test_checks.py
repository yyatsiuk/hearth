"""Which blocked results name `hearth unlock`, and what they say."""

from datetime import UTC, datetime

import pytest

from hearth.engine.detect.checks import passable, stale_pass, with_unlock_hint
from hearth.engine.detect.verdict import GENERIC_ADVICE
from hearth.models import BlockInfo, Document, Status

URL = "https://example.com/a?x=1&y=2"
GENERIC = "This site requires a human-operated browser. Do not retry; open it in your own browser."


def result(status: Status, kind: str, suggestion: str = GENERIC) -> Document:
    return Document(
        url=URL,
        final_url=URL,
        status=status,
        fetched_at=datetime.now(UTC),
        block=BlockInfo(kind=kind, evidence="evidence", suggestion=suggestion),
    )


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        ("blocked", "cloudflare_challenge"),
        ("blocked", "datadome"),
        ("blocked", "perimeterx"),
        ("blocked", "waf_generic"),
        ("blocked", "verification_widget"),
        ("consent_wall", "consent_required"),
    ],
)
def test_checks_a_person_can_pass_name_the_exact_command(status: Status, kind: str) -> None:
    hinted = with_unlock_hint(result(status, kind), URL)
    assert passable(hinted)
    assert hinted.block is not None
    assert "run `hearth unlock 'https://example.com/a?x=1&y=2'`" in hinted.block.suggestion
    assert hinted.block.kind == kind and hinted.block.evidence == "evidence"
    assert "human-operated browser" not in hinted.block.suggestion  # generic advice replaced
    assert len(hinted.block.suggestion) < 200  # an agent reads it every time


def test_the_detector_generic_advice_is_what_the_hint_replaces() -> None:
    assert GENERIC in GENERIC_ADVICE


def test_site_specific_advice_is_kept_and_unlock_is_the_second_option() -> None:
    # Reddit's "prove your humanity" page: the adapter's API-credential advice is the
    # lasting fix, so the unlock option must not replace it.
    advice = "For public Reddit threads, configure [adapters.reddit] client_id and client_secret."
    hinted = with_unlock_hint(result("blocked", "waf_generic", advice), URL)
    assert hinted.block is not None
    assert hinted.block.suggestion.startswith(advice + " Or a person can pass this check once")
    assert "run `hearth unlock 'https://example.com/a?x=1&y=2'`" in hinted.block.suggestion
    assert with_unlock_hint(hinted, URL) == hinted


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
    stale = with_unlock_hint(
        stale_pass(result("blocked", "cloudflare_challenge"), "example.com"), URL
    )
    assert stale.block is not None
    assert "pass for example.com expired and was removed" in stale.block.suggestion
    assert "no longer passes it" in stale.block.evidence
    assert with_unlock_hint(stale, URL) == stale
