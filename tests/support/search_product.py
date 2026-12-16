"""Check parallel CLI and MCP search against a synthetic local backend.

Run manually: uv run python -m tests.support.search_product
"""

import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from hearth.models import Document, ScrapeOptions

REPO = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


class LargeFixtureEngine:
    def __init__(self, **kwargs: object) -> None:
        pass

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> Document:
        return Document(
            url=url,
            final_url=url,
            status="ok",
            fetched_at=datetime.now(UTC),
            markdown="x" * 1_400_000,
        )

    async def close(self) -> None:
        pass


class SearchBackend(BaseHTTPRequestHandler):
    lock: ClassVar[Lock] = Lock()
    active: ClassVar[int] = 0
    peak: ClassVar[int] = 0
    starts: ClassVar[list[float]] = []
    ends: ClassVar[list[float]] = []

    def do_GET(self) -> None:
        inventory = self.path == "/config"
        query = "" if inventory else parse_qs(urlsplit(self.path).query)["q"][0]
        cls = type(self)
        with cls.lock:
            cls.active += 1
            cls.peak = max(cls.peak, cls.active)
            if not inventory:
                cls.starts.append(time.monotonic())
        try:
            if inventory:
                self.respond(200, {"engines": [{"name": "fixture", "categories": ["general"]}]})
                return
            time.sleep(0.4)
            if query.endswith("bad"):
                self.respond(503, {"error": "synthetic backend failure"})
            elif query.startswith("large-"):
                self.respond(
                    200,
                    {
                        "results": [
                            {
                                "title": "large",
                                "url": f"http://127.0.0.1/{query}/{i}",
                                "engines": ["fixture"],
                            }
                            for i in range(5)
                        ]
                    },
                )
            else:
                self.respond(
                    200,
                    {
                        "results": [
                            {
                                "title": "synthetic " + "x" * 30_000,
                                "url": "https://example.com/" + query,
                                "engines": ["fixture"],
                            }
                        ],
                        "unresponsive_engines": [],
                    },
                )
        finally:
            with cls.lock:
                cls.active -= 1
                if not inventory:
                    cls.ends.append(time.monotonic())

    def respond(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def cli(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "hearth.cli", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=150,
        check=False,
        encoding="utf-8",
    )


def doctor_canary(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    code = """
import asyncio
import hearth.setup.doctor as doctor
async def local(settings):
    return [], True
async def scrape():
    return doctor.Check(name='fixture', passed=True, detail='fixture')
doctor._local_checks = local
doctor._scrape_canary = scrape
async def run():
    report = await doctor.diagnose()
    assert any(check.name == 'Engine fixture' and check.passed for check in report.checks), report
asyncio.run(run())
"""
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=150,
        check=False,
        encoding="utf-8",
    )


async def run_checks(env: dict[str, str]) -> None:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp.server"], cwd=str(REPO), env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        cli_text = asyncio.to_thread(cli, env, "batch-search", "cli-a", "cli-bad", "cli-c")
        cli_json = asyncio.to_thread(
            cli, env, "batch-search", "json-a", "json-bad", "json-c", "--json"
        )
        mcp_call = session.call_tool("batch_search", {"queries": ["mcp-a", "mcp-bad", "mcp-c"]})
        doctor_call = asyncio.to_thread(doctor_canary, env)
        text_result, json_result, mcp_result, doctor_result = await asyncio.gather(
            cli_text, cli_json, mcp_call, doctor_call
        )
    assert text_result.returncode == 0, text_result.stderr
    assert json_result.returncode == 0, json_result.stderr
    assert doctor_result.returncode == 0, doctor_result.stderr
    assert not mcp_result.is_error, mcp_result
    mcp_text = "\n".join(item.text for item in mcp_result.content if item.type == "text")
    for text, prefix in ((text_result.stdout, "cli"), (mcp_text, "mcp")):
        assert len(text) <= 60_001
        positions = [text.index(f"Search: {prefix}-{suffix}") for suffix in ("a", "bad", "c")]
        assert positions == sorted(positions)
        assert "invalid or failed response" in text and text.count("Engine health:") == 3
        assert "TRUNCATED" in text
    data = json.loads(json_result.stdout)
    assert [item["query"] for item in data] == ["json-a", "json-bad", "json-c"]
    assert data[0]["results"] and data[1]["warnings"] and data[2]["results"]
    assert len(SearchBackend.starts) == 10 and SearchBackend.peak == 2
    assert SearchBackend.starts[1] < SearchBackend.ends[0]
    gaps = [b - a for a, b in zip(SearchBackend.starts, SearchBackend.starts[1:], strict=False)]
    logger.info(
        "PASS CLI text/JSON, MCP and doctor: ordered failures and health; peak=%s",
        SearchBackend.peak,
    )
    logger.info(
        "PASS text budgets: CLI=%s, MCP=%s characters", len(text_result.stdout), len(mcp_text)
    )
    logger.info("Minimum backend arrival gap: %.6f s (dispatch interval 0.05 s)", min(gaps))
    large = await asyncio.to_thread(
        cli, env, "batch-search", *(f"large-{i}" for i in range(10)), "--scrape", "5", "--json"
    )
    assert large.returncode == 0, large.stderr
    large_data = json.loads(large.stdout)
    assert len(large_data) == 10 and len(large.stdout.encode()) < 10_000_000
    assert all(len(item["results"]) == 5 and item["warnings"] for item in large_data)
    assert all(len(item["results"][0]["document"]["markdown"]) <= 6100 for item in large_data)
    logger.info(
        "PASS large batch: 50 document excerpts, %s bytes on CLI", len(large.stdout.encode())
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    server = ThreadingHTTPServer(("127.0.0.1", 0), SearchBackend)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    hearth_home = Path.home() / ".hearth"
    hearth_home.mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="search-product-", dir=hearth_home) as directory:
            home = Path(directory)
            (home / "config.toml").write_text(
                f'[search]\nsearxng_url = "http://127.0.0.1:{server.server_port}"\n'
                "min_interval_s = 0.05\n"
                "[policy_defaults]\nallow_private_hosts = true\n"
                "default_min_interval_s = 0\ndefault_jitter_s = 0\n",
                encoding="utf-8",
            )
            policy = home / "policy.toml"
            policy.write_text("", encoding="utf-8")
            env = {key: value for key, value in os.environ.items() if not key.startswith("HEARTH_")}
            env.update(
                HEARTH_HOME=str(home),
                HEARTH_POLICY_FILE=str(policy),
                HEARTH_ENGINE="tests.support.search_product:LargeFixtureEngine",
            )
            try:
                started = cli(env, "daemon", "start")
                assert started.returncode == 0, started.stdout + started.stderr
                asyncio.run(run_checks(env))
            finally:
                stopped = cli(env, "daemon", "stop")
                assert stopped.returncode == 0, stopped.stdout + stopped.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main()
