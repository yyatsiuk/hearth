"""Manual process-level acceptance check. Run: uv run python -m tests.support.check_service."""

import asyncio
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from hearth.config.daemon_paths import paths
from hearth.daemon.lifecycle import probe_health
from tests.support.site_server import fixture_site

logger = logging.getLogger(__name__)
REPO = Path(__file__).resolve().parents[2]


def command(home: Path, name: str, *args: str) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "hearth.cli", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=150,
        check=False,
        encoding="utf-8",
    )
    (home / "checks" / f"{name}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"{name} failed ({result.returncode}): {result.stderr[-2000:]}")
    return result.stdout


async def check_mcp() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "hearth.mcp.server"],
        cwd=str(REPO),
        env={**os.environ, "HEARTH_OUTPUT__DEFAULT_MAX_CHARS": "30"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        initialized = await session.initialize()
        info = initialized.model_dump(by_alias=True)
        assert info["serverInfo"]["name"] == "hearth"
        listed = await session.list_tools()
        assert {tool.name for tool in listed.tools} == {
            "scrape",
            "batch_scrape",
            "search",
            "map",
            "crawl",
            "crawl_status",
        }
        scrape_tool = next(tool for tool in listed.tools if tool.name == "scrape")
        schema = scrape_tool.model_dump(by_alias=True)["inputSchema"]
        assert schema["properties"]["max_chars"]["default"] == 30
        result = await session.call_tool(
            "scrape", {"url": "https://example.com", "max_chars": 30000}
        )
        wire = result.model_dump(by_alias=True)
        assert not wire.get("isError", False)
        assert "Example Domain" in json.dumps(wire)


def _check_process_gone(pid: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    raise AssertionError(f"Daemon PID {pid} still exists")


def _check_restart(home: Path) -> None:
    before = asyncio.run(probe_health())
    assert before
    source = REPO / "src/hearth/daemon/build.py"
    original = source.read_bytes()
    try:
        source.write_bytes(original + b"\n# Temporary service acceptance build-id probe.\n")
        command(home, "restart-scrape", "scrape", "https://example.com", "--json")
        after = asyncio.run(probe_health())
        assert after and after.pid != before.pid and after.build_id != before.build_id
        _check_process_gone(before.pid)
        logger.info("PASS source edit restarted daemon: PID %s -> %s", before.pid, after.pid)
    finally:
        source.write_bytes(original)
    command(home, "restored-source-scrape", "scrape", "https://example.com", "--json")


def _check_site(home: Path) -> None:
    with fixture_site() as url:
        mapped = command(home, "map", "map", url)
        assert url + "guide" in mapped and url + "api" in mapped
        destination = home / "checks" / "crawl"
        crawled = command(
            home, "crawl", "crawl", url, "-o", str(destination), "--limit", "5", "--depth", "2"
        )
        assert "done" in crawled
        index = json.loads((destination / "index.json").read_text(encoding="utf-8"))
        pages = index["pages"]
        assert len(pages) == 5 and sum(p["file"] is not None for p in pages) == 4
        assert all(not p["url"].endswith("/private") for p in pages)
        assert any(p["status"] == "not_found" for p in pages)
        assert (destination / "index.md").is_file()
        assert all((destination / p["file"]).is_file() for p in pages if p["file"])
        logger.info(
            "PASS map and crawl: synthetic docs, 5 indexed pages, "
            "4 Markdown files, robots exclusion"
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    home = Path(tempfile.mkdtemp(prefix="hearth-service-check-", dir="/tmp"))
    os.environ["HEARTH_HOME"] = str(home)
    os.environ["HEARTH_ENGINE"] = "tests.support.http_engine:HttpEngine"
    os.environ["HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS"] = "true"
    os.environ["HEARTH_POLICY"] = '[{"host":"127.0.0.1","min_interval_s":0,"max_concurrency":2}]'
    (home / "checks").mkdir()
    logger.info("HEARTH_HOME=%s", home)
    evidence: dict[str, bool] = {}
    try:
        first = command(home, "cold-scrape", "scrape", "https://example.com")
        assert "Example Domain" in first and "via direct" in first
        health = asyncio.run(probe_health())
        assert health
        assert stat.S_IMODE(paths().socket.stat().st_mode) == 0o600
        assert stat.S_IMODE((home / "run").stat().st_mode) == 0o700
        evidence["e2e_cold_scrape"] = True
        logger.info("PASS cold CLI scrape started PID %s; socket 0600, directory 0700", health.pid)
        second = json.loads(
            command(home, "cached-scrape", "scrape", "https://example.com", "--json")
        )
        assert second["cached"] is True and second["tier"] == "cache"
        evidence["e2e_cached_scrape"] = True
        logger.info("PASS second CLI scrape used the shared cache")
        asyncio.run(check_mcp())
        evidence["e2e_mcp"] = True
        logger.info("PASS MCP stdio initialize, tools/list (6 tools), tools/call scrape")
        searched = command(home, "search", "search", "python asyncio", "-n", "5")
        assert "Engine health:" in searched and "Zero results" not in searched and "1. " in searched
        evidence["e2e_search"] = True
        logger.info("PASS live SearXNG search: %s", searched.split("Engine health:")[-1].strip())
        _check_site(home)
        evidence["e2e_map_crawl"] = True
        _check_restart(home)
        evidence["e2e_build_restart"] = True
        command(home, "stats", "stats")
        command(home, "cache-stats", "cache", "stats")
        health = asyncio.run(probe_health())
        assert health
        command(home, "stop", "daemon", "stop")
        assert not paths().socket.exists()
        _check_process_gone(health.pid)
        evidence["e2e_stop"] = True
        logger.info("PASS daemon stop: no process and no socket")
    finally:
        if asyncio.run(probe_health()):
            command(home, "cleanup-stop", "daemon", "stop")
        (home / "checks/evidence.json").write_text(
            json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
        )
        logger.info("Acceptance artifacts: %s", home / "checks")


if __name__ == "__main__":
    main()
