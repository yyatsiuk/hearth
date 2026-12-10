"""Which blocked results name `hearth unlock`, and what they say."""

from datetime import UTC, datetime

import pytest

from hearth.engine.detect.checks import passable, stale_pass, with_unlock_hint
from hearth.engine.detect.verdict import GENERIC_ADVICE
from hearth.models import BlockInfo, Diagnostics, Document, Status
from hearth.output.render import render_document
from hearth.tools.caller import Surface, replying
from hearth.tools.sets import ToolSet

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


def _next_step(document: Document, source: Surface, tool_set: ToolSet) -> str:
    with replying(source, "scrape", tool_set):
        return render_document(document).splitlines()[-1]


TOOL_STEP = (
    'call unlock(url="https://example.com/a?x=1&y=2"). It opens a Chrome window, alerts the '
    "user and returns the page once they pass."
)


@pytest.mark.parametrize("tool_set", ["core", "research", "all"])
def test_an_agent_with_the_unlock_tool_is_told_to_call_it(tool_set: ToolSet) -> None:
    # 2026-12-10: agents told to "ask the user to run `hearth unlock`" reported BLOCKED and
    # moved on; the page read once the user passed the check in the window.
    hinted = with_unlock_hint(result("blocked", "cloudflare_challenge"), URL)
    assert _next_step(hinted, "mcp", tool_set) == (
        f"Next step: A person can pass this check: {TOOL_STEP} Do not retry before that."
    )


def test_a_connection_without_the_tool_and_the_cli_keep_the_command() -> None:
    hinted = with_unlock_hint(result("blocked", "cloudflare_challenge"), URL)
    command = "`hearth unlock 'https://example.com/a?x=1&y=2'`, then retry once."
    expected = f"ask the user to run {command} Do not retry before that."
    assert _next_step(hinted, "mcp", "small").endswith(expected)
    cli = _next_step(hinted, "cli", "all")
    assert cli.endswith(f"opens: run {command} Do not retry before that.")
    assert "unlock(url=" not in cli


def test_a_stale_pass_names_the_tool_again() -> None:
    stale = with_unlock_hint(
        stale_pass(result("blocked", "cloudflare_challenge"), "example.com"), URL
    )
    assert _next_step(stale, "mcp", "core") == (
        "Next step: The pass for example.com expired and was removed. "
        + TOOL_STEP.replace("call unlock(", "Call unlock(").replace(").", ") again.", 1)
    )


def test_site_advice_stays_first_when_the_tool_is_named() -> None:
    advice = "For public Reddit threads, configure [adapters.reddit] client_id and client_secret."
    hinted = with_unlock_hint(result("blocked", "waf_generic", advice), URL)
    step = _next_step(hinted, "mcp", "core")
    assert step.startswith(f"Next step: {advice} Or a person can pass this check: call unlock(")


def test_an_archived_copy_names_the_tool_for_the_live_page() -> None:
    copy = Document(
        url=URL,
        final_url=URL,
        status="ok",
        markdown="Archived body",
        fetched_at=datetime.now(UTC),
        diagnostics=Diagnostics(warnings=("archived_copy",)),
        meta={"original_state": "is blocked (cloudflare_challenge)"},
    )
    hinted = with_unlock_hint(copy, URL)
    with replying("mcp", "scrape", "core"):
        mcp = render_document(hinted)
    with replying("mcp", "scrape", "small"):
        small = render_document(hinted)
    assert f"To read the live page, {TOOL_STEP}" in mcp
    assert "To read the live page, ask the user to run `hearth unlock " in small


@pytest.mark.parametrize("source", ["cli", "mcp"])
def test_the_tool_advice_is_never_shorter_than_the_command_it_replaces(source: Surface) -> None:
    # Batch replies reserve notice widths from the MCP wording (tools/caller.py, notice_budget).
    for document in (
        with_unlock_hint(result("blocked", "cloudflare_challenge"), URL),
        with_unlock_hint(stale_pass(result("blocked", "datadome"), "example.com"), URL),
    ):
        tool = _next_step(document, "mcp", "all")
        assert len(tool) >= len(_next_step(document, source, "small"))
