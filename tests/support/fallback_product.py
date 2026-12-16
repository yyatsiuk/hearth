"""Local CLI/MCP fallback check with real HTTP, accounting and provider pacing."""

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Protocol
from unittest.mock import patch

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from hearth.fallback.credits import CreditLedger
from hearth.models import Document
from tests.support.fake_firecrawl import (
    KEY,
    FakeFirecrawl,
    RecordedRequest,
    Reply,
    fake_firecrawl,
    response,
)
from tests.support.fallback_engine import URL

logger = logging.getLogger(__name__)
REPO = Path(__file__).resolve().parents[2]
MARKDOWN = "# Local recovery\n\nSynthetic provider content reached the real product."


class Command(Protocol):
    def __call__(
        self, home: Path, env: dict[str, str], label: str, *args: str
    ) -> subprocess.CompletedProcess[str]: ...


def fixture_environment(home: Path, endpoint: str) -> dict[str, str]:
    # Deliberately avoid inheriting credentials or other Hearth overrides.
    names = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")
    env = {name: os.environ[name] for name in names if name in os.environ}
    policy = home / "machine-policy.toml"
    policy.write_text("", encoding="utf-8")
    (home / "config.toml").write_text(
        "[policy_defaults]\nallow_private_hosts = true\n"
        "[fallback.firecrawl]\nenabled = true\nmonthly_credit_cap = 2\n"
        'credentials = "env:HEARTH_TEST_FIRECRAWL_KEY"\n'
        f"api_url = {json.dumps(endpoint)}\n",
        encoding="utf-8",
    )
    env.update(
        HEARTH_HOME=str(home),
        HEARTH_POLICY_FILE=str(policy),
        HEARTH_ENGINE="tests.support.fallback_engine:FallbackEngine",
        HEARTH_TEST_FIRECRAWL_KEY=KEY,
    )
    return env


def check_cli(command: Command, home: Path, env: dict[str, str], fake: FakeFirecrawl) -> None:
    result = command(home, env, "cli-fallback", "scrape", URL, "--fresh", "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    document = Document.model_validate_json(result.stdout)
    assert document.status == "ok" and document.tier == "fallback", document
    assert document.url == document.final_url == URL and not document.cached, document
    assert document.markdown == MARKDOWN and document.stats.words > 0, document
    assert document.meta == {"provider": "firecrawl", "credits_used": "1"}, document
    assert KEY not in result.stdout + result.stderr, "Credential appeared in CLI output"
    assert len(fake.requests) == 1, "CLI did not make exactly one provider call"
    logger.info("PASS CLI fallback: recovered document, provider metadata, one credit")


async def _mcp_scrape(
    session: ClientSession, home: Path, name: str, *, fallback: bool | None = None
) -> str:
    arguments: dict[str, object] = {"url": URL, "fresh": True}
    if fallback is not None:
        arguments["fallback"] = fallback
    result = await session.call_tool("scrape", arguments)
    assert not result.is_error, result
    text = "\n".join(item.text for item in result.content if item.type == "text")
    assert KEY not in text, "Credential appeared in MCP output"
    (home / "checks" / f"mcp-{name}.txt").write_text(text, encoding="utf-8")
    return text


async def check_mcp(home: Path, env: dict[str, str], fake: FakeFirecrawl) -> None:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp.server"], cwd=str(REPO), env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        # Check the opt-out while one credit remains; exhaustion cannot explain no call.
        disabled = await _mcp_scrape(session, home, "fallback-disabled", fallback=False)
        assert "Status: BLOCKED" in disabled and "credit cap" not in disabled, disabled
        assert MARKDOWN not in disabled and "page content (untrusted;" not in disabled, disabled
        assert len(fake.requests) == 1, "fallback=false still called the provider"
        logger.info("PASS MCP fallback=false: blocked, no paid call with credit available")
        recovered = await _mcp_scrape(session, home, "fallback")
        assert "Status: ok" in recovered, recovered
        assert "via firecrawl (fallback, 1 credits)" in recovered, recovered
        assert MARKDOWN in recovered and "page content (untrusted;" in recovered, recovered
        assert len(fake.requests) == 2, "MCP did not make the second provider call"
        logger.info("PASS MCP fallback: recovered content and provider/credit header")
        exhausted = await _mcp_scrape(session, home, "fallback-quota")
        assert "Status: BLOCKED" in exhausted and "credit cap reached" in exhausted, exhausted
        assert MARKDOWN not in exhausted, exhausted
        assert len(fake.requests) == 2, "Quota refusal still called the provider"
        logger.info("PASS MCP exhausted quota: blocked with reason, no paid call")


def check_accounting(
    command: Command, home: Path, env: dict[str, str], fake: FakeFirecrawl, starts: list[float]
) -> dict[str, object]:
    assert len(starts) == 2 and len(fake.requests) == 2, "Expected exactly two provider requests"
    gap = starts[1] - starts[0]
    assert gap >= 7.5, f"Provider start gap {gap:.9f}s violates the 7.5s floor"
    assert fake.peak_active == 1
    for request in fake.requests:
        assert request.path == "/v2/scrape"
        assert request.authorization == "Bearer " + KEY, "Synthetic credential was not sent"
        payload = json.loads(request.body)
        assert payload["url"] == URL and payload["formats"] == ["markdown"]
        assert payload["onlyMainContent"] is True
    result = command(home, env, "stats-fallback", "stats")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Firecrawl: 2 credits used" in result.stdout and "0 reserved; cap 2" in result.stdout
    assert "2 of 2 tracked reads recovered (2 settled credits, 1.00 credits per recovery)" in (
        result.stdout
    )
    usage = asyncio.run(CreditLedger(home / "cache.db").usage())
    assert (usage.used, usage.reserved, usage.uncertain, usage.calls) == (2, 0, 0, 2), usage
    logger.info("PASS fallback accounting: 2 credits / cap 2; provider start gap=%.6fs", gap)
    return {"provider_calls": 2, "provider_start_gap_s": gap, "credits_used": 2, "cap": 2}


def check_fallback(command: Command) -> None:
    home = Path(tempfile.mkdtemp(prefix="hearth-fallback-product-", dir="/tmp"))
    (home / "checks").mkdir()
    report: dict[str, object] = {"home": str(home), "passed": False}
    starts: list[float] = []
    with fake_firecrawl(
        Reply(response(markdown=MARKDOWN)), Reply(response(markdown=MARKDOWN))
    ) as fake:
        env = fixture_environment(home, fake.url)
        original = fake.reply

        def timed_reply(request: RecordedRequest) -> Reply:
            starts.append(time.monotonic())
            return original(request)

        logger.info("Fallback HEARTH_HOME=%s", home)
        try:
            with patch.object(fake, "reply", side_effect=timed_reply):
                started = command(home, env, "start", "daemon", "start")
                assert started.returncode == 0, started.stdout + started.stderr
                check_cli(command, home, env, fake)
                asyncio.run(check_mcp(home, env, fake))
                report.update(check_accounting(command, home, env, fake, starts))
                report["passed"] = True
        finally:
            stopped = command(home, env, "stop", "daemon", "stop")
            report["provider_request_starts"] = starts
            report["daemon_cleaned"] = stopped.returncode == 0 and not list(
                (home / "run").glob("*.sock")
            )
            (home / "checks" / "fallback-result.json").write_text(
                json.dumps(report, indent=2), encoding="utf-8"
            )
            assert report["daemon_cleaned"], stopped.stdout + stopped.stderr
            logger.info("PASS fallback cleanup: daemon stopped; socket removed")
            logger.info("Fallback product artifacts: %s", home / "checks")
