"""Real CLI/MCP routing through an authenticating owned proxy and synthetic origin."""

import argparse
import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Protocol

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from hearth.models import Document
from tests.support.auth_proxy import PASSWORD, USERNAME, AuthProxy
from tests.support.egress_engine import NONLOCAL_DENIED, REFERENCE
from tests.support.egress_site import (
    CHILD_MARKER,
    MAIN_MARKER,
    TEXT_MARKER,
    EgressSite,
    egress_site,
)

logger = logging.getLogger(__name__)
REPO = Path(__file__).resolve().parents[2]
FIXTURE_POLICY = '[[policy]]\nhost="google.com"\ndeny=true\n'


class Command(Protocol):
    def __call__(
        self, home: Path, env: dict[str, str], label: str, *args: str
    ) -> subprocess.CompletedProcess[str]: ...


def fixture_environment(home: Path, proxy: str, *, route: str = "nord") -> dict[str, str]:
    names = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")
    env = {name: os.environ[name] for name in names if name in os.environ}
    policy = home / "machine-policy.toml"
    policy.write_text(FIXTURE_POLICY, encoding="utf-8")
    (home / "config.toml").write_text(
        "[policy_defaults]\nallow_private_hosts=true\n"
        "default_min_interval_s=0\ndefault_jitter_s=0\n"
        f"[egress.nord]\nproxy={json.dumps(proxy)}\ncredentials={json.dumps(REFERENCE)}\n"
        f"[routing]\nscrape={json.dumps(route)}\nbatch={json.dumps(route)}\n"
        f"crawl={json.dumps(route)}\neval={json.dumps(route)}\n",
        encoding="utf-8",
    )
    env.update(
        HEARTH_HOME=str(home),
        HEARTH_POLICY_FILE=str(policy),
        HEARTH_ENGINE="tests.support.egress_engine:EgressEngine",
    )
    return env


def _secret_free(text: str) -> None:
    encoded = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
    assert all(value not in text for value in (USERNAME, PASSWORD, encoded)), "Credential exposed"


async def _cli_document(
    command: Command,
    home: Path,
    env: dict[str, str],
    name: str,
    url: str,
    *,
    route: str = "nord",
    status: str = "ok",
    tier: str = "direct",
) -> Document:
    result = await asyncio.to_thread(command, home, env, name, "scrape", url, "--fresh", "--json")
    _secret_free(result.stdout + result.stderr)
    document = Document.model_validate_json(result.stdout)
    assert result.returncode == (0 if status == "ok" else 1), result.stdout + result.stderr
    assert document.status == status and document.diagnostics.egress == route, document
    assert not document.cached, document
    if status == "ok":
        assert document.tier == tier and document.stats.words > 0, document
    return document


async def _mcp_document(session: ClientSession, home: Path, name: str, url: str) -> str:
    result = await session.call_tool("scrape", {"url": url, "fresh": True})
    assert not result.is_error, result
    text = "\n".join(item.text for item in result.content if item.type == "text")
    _secret_free(text)
    (home / "checks" / (name + ".txt")).write_text(text, encoding="utf-8")
    return text


def _proxy_delivery(site: EgressSite, proxy: AuthProxy, before: int, minimum: int = 1) -> None:
    received = proxy.targets[before:]
    assert len(received) >= minimum, "Origin was reached without the required upstream proxy"
    assert all(port == site.port for _, port in received), received
    assert not any(hit.proxy_authorization_present for hit in site.hits)


async def _mcp_checks(
    home: Path, env: dict[str, str], site: EgressSite, proxy: AuthProxy, *, browser: bool
) -> None:
    parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp.server"], cwd=str(REPO), env=env
    )
    async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        before = len(proxy.targets)
        text = await _mcp_document(session, home, "mcp-egress-text", site.base + "/notes.txt")
        assert all(
            value in text
            for value in ("Status: ok", "Network route: nord", "via direct", TEXT_MARKER)
        ), text
        _proxy_delivery(site, proxy, before)
        if browser:
            before = len(proxy.targets)
            text = await _mcp_document(session, home, "mcp-egress-browser", site.base + "/article")
            text = text.replace("\\_", "_")
            assert all(
                value in text
                for value in ("Network route: nord", "via browser", MAIN_MARKER, CHILD_MARKER)
            ), text
            _proxy_delivery(site, proxy, before, minimum=2)
        logger.info("PASS MCP egress: content and route header; upstream proxy received traffic")
        proxy.reject_auth = True
        before_hits = len(site.hits)
        text = await _mcp_document(session, home, "mcp-egress-bad-auth", site.base + "/notes.txt")
        assert "egress_unavailable" in text and TEXT_MARKER not in text, text
        assert len(site.hits) == before_hits, "Bad proxy auth leaked a request to the direct origin"
        proxy.reject_auth = False


async def _pin_check(
    command: Command, home: Path, env: dict[str, str], site: EgressSite, proxy: AuthProxy
) -> None:
    policy = home / "machine-policy.toml"
    policy.write_text(
        FIXTURE_POLICY + '[[policy]]\nhost="localhost"\negress="direct"\n', encoding="utf-8"
    )
    before, before_hits = len(proxy.targets), len(site.hits)
    document = await _cli_document(
        command,
        home,
        env,
        "cli-egress-machine-pin",
        f"http://localhost:{site.port}/notes.txt",
        route="direct",
    )
    assert TEXT_MARKER in document.markdown
    assert len(site.hits) == before_hits + 1 and len(proxy.targets) == before
    before = len(proxy.targets)
    document = await _cli_document(
        command, home, env, "cli-egress-default", site.base + "/notes.txt"
    )
    assert TEXT_MARKER in document.markdown
    _proxy_delivery(site, proxy, before)
    logger.info("PASS machine egress pin: localhost direct; other destination still uses nord")


async def _crawl_failure(
    command: Command,
    home: Path,
    env: dict[str, str],
    site: EgressSite,
) -> None:
    before = len(site.hits)
    result = await asyncio.to_thread(
        command,
        home,
        env,
        "cli-egress-crawl-failure",
        "crawl",
        site.base,
        "-o",
        str(home / "failed-crawl"),
    )
    text = result.stdout + result.stderr
    _secret_free(text)
    assert result.returncode == 1, text
    assert all(
        part in text
        for part in (
            "Status: ERROR (egress_unavailable)",
            "Evidence:",
            "Next step:",
            "proxy",
        )
    ), text
    assert "Daemon request failed" not in text and len(site.hits) == before
    logger.info("PASS CLI crawl egress failure: readable failure; no direct origin traffic")


async def _run(command: Command, *, browser: bool, negative_control: bool) -> None:
    home = Path(tempfile.mkdtemp(prefix="hearth-egress-product-", dir="/tmp"))
    (home / "checks").mkdir()
    report: dict[str, object] = {"home": str(home), "passed": False, "browser": browser}
    with egress_site() as site:
        async with AuthProxy("socks5", (site.port,)) as proxy:
            route = "direct" if negative_control else "nord"
            env = fixture_environment(home, proxy.url, route=route)
            logger.info("Egress HEARTH_HOME=%s", home)
            try:
                started = await asyncio.to_thread(command, home, env, "start", "daemon", "start")
                assert started.returncode == 0, started.stdout + started.stderr
                document = await _cli_document(
                    command, home, env, "cli-egress-text", site.base + "/notes.txt", route=route
                )
                assert TEXT_MARKER in document.markdown
                _proxy_delivery(
                    site, proxy, 0
                )  # The intentional direct negative control fails here.
                if browser:
                    before = len(proxy.targets)
                    document = await _cli_document(
                        command,
                        home,
                        env,
                        "cli-egress-browser",
                        site.base + "/article",
                        tier="browser",
                    )
                    rendered = document.markdown.replace("\\_", "_")
                    assert MAIN_MARKER in rendered and CHILD_MARKER in rendered
                    _proxy_delivery(site, proxy, before, minimum=2)
                await _mcp_checks(home, env, site, proxy, browser=browser)
                await _pin_check(command, home, env, site, proxy)
                proxy.reject_auth = True
                before_hits = len(site.hits)
                refused = await _cli_document(
                    command,
                    home,
                    env,
                    "cli-egress-bad-auth",
                    site.base + "/notes.txt",
                    status="error",
                )
                assert refused.block and refused.block.kind == "egress_unavailable", refused
                assert len(site.hits) == before_hits, "Failed proxy fell back to the direct origin"
                await _crawl_failure(command, home, env, site)
                report["passed"] = True
                logger.info(
                    "PASS CLI egress: bad auth is egress_unavailable; no direct origin traffic"
                )
            finally:
                await _cleanup(command, home, env, site, proxy, report)


async def _cleanup(
    command: Command,
    home: Path,
    env: dict[str, str],
    site: EgressSite,
    proxy: AuthProxy,
    report: dict[str, object],
) -> None:
    stopped = await asyncio.to_thread(command, home, env, "stop", "daemon", "stop")
    report.update(
        daemon_cleaned=stopped.returncode == 0 and not list((home / "run").glob("*.sock")),
        proxy_kind=proxy.kind,
        proxy_targets=proxy.targets,
        proxy_auth_attempts=proxy.auth_attempts,
        origin_hits=[{"path": hit.path, "host": hit.host} for hit in site.hits],
    )
    nonlocal_attempts = 0
    for folder in (home / "checks", home / "logs"):
        if folder.exists():
            for path in folder.iterdir():
                if path.is_file():
                    text = path.read_text(encoding="utf-8")
                    _secret_free(text)
                    nonlocal_attempts += text.count(NONLOCAL_DENIED)
    report["nonlocal_attempts"] = nonlocal_attempts
    if nonlocal_attempts:
        report["passed"] = False
    (home / "checks" / "egress-result.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    assert nonlocal_attempts == 0, "Chrome attempted a non-fixture destination"
    assert report["daemon_cleaned"], stopped.stdout + stopped.stderr
    logger.info("PASS egress cleanup: daemon stopped; socket removed")
    logger.info("Egress product artifacts: %s", home / "checks")


def check_egress(command: Command, *, browser: bool = True, negative_control: bool = False) -> None:
    asyncio.run(_run(command, browser=browser, negative_control=negative_control))


def main() -> None:
    # The shared runner imports check_egress, so its command helper is loaded lazily here.
    from tests.support.check_product import command  # noqa: PLC0415

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http-only", action="store_true", help="Do not start Chrome")
    parser.add_argument(
        "--negative-control", action="store_true", help="Expect proxy assertion failure"
    )
    args = parser.parse_args()
    check_egress(command, browser=not args.http_only, negative_control=args.negative_control)


if __name__ == "__main__":
    main()
