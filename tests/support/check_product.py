"""Manual real-engine check: uv run python -m tests.support.check_product (never in CI)."""

import argparse
import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from hearth.models import CrawlResult, Document
from tests.support.egress_product import check_egress
from tests.support.fallback_product import check_fallback
from tests.support.local_product import LocalProductHandler, local_product_server

logger = logging.getLogger(__name__)
REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Probe:
    name: str
    url: str
    tier: str
    needle: str
    status: str = "ok"


PROBES = (
    Probe("IPv6 HTML", "https://example.com", "browser", "documentation examples"),
    Probe("PDF", "https://raft.github.io/raft.pdf", "direct", "Consensus"),
    Probe("adapter", "https://news.ycombinator.com/item?id=8863", "adapter", "Dropbox"),
    Probe(
        "blocked",
        "https://www.reddit.com/r/programming/comments/8j5tm/"
        "ask_proggit_what_programming_book_has_been_your/",
        "browser",
        "",
        "blocked",
    ),
)


def command(
    home: Path, env: dict[str, str], label: str, *args: str
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, "-m", "hearth.cli", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=150,
        check=False,
        encoding="utf-8",
    )
    (home / "checks" / f"{label}.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    return result


def check_cli(home: Path, env: dict[str, str], probe: Probe) -> None:
    result = command(home, env, f"cli-{probe.name}", "scrape", probe.url, "--fresh", "--json")
    doc = Document.model_validate_json(result.stdout)
    assert result.returncode == (0 if probe.status == "ok" else 1), result.stdout
    assert doc.status == probe.status and doc.tier == probe.tier, result.stdout
    assert not doc.cached, result.stdout
    if probe.name == "IPv6 HTML":
        assert doc.diagnostics.connected_ip_version == 6, "CLI browser must connect over IPv6"
    if probe.status == "ok":
        assert probe.needle in doc.markdown and doc.stats.words > 0, result.stdout
    else:
        assert not doc.markdown and doc.block and doc.block.evidence, result.stdout
    logger.info(
        "PASS CLI %-9s status=%s tier=%s words=%s%s",
        probe.name,
        doc.status,
        doc.tier,
        doc.stats.words,
        " peer=IPv6" if probe.name == "IPv6 HTML" else "",
    )


def scrape_records(home: Path) -> list[dict[str, object]]:
    log = home / "logs/hearthd.jsonl"
    records = (
        [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        if log.exists()
        else []
    )
    return [record for record in records if record.get("operation") == "scrape"]


async def check_mcp(home: Path, env: dict[str, str], probes: tuple[Probe, ...] = PROBES) -> None:
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "hearth.mcp.server"], cwd=str(REPO), env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        for probe in probes:
            before = len(scrape_records(home))
            result = await session.call_tool("scrape", {"url": probe.url, "fresh": True})
            assert not result.is_error, result
            text = "\n".join(item.text for item in result.content if item.type == "text")
            (home / "checks" / f"mcp-{probe.name}.txt").write_text(text, encoding="utf-8")
            records = scrape_records(home)
            assert len(records) == before + 1, records
            record = records[-1]
            # MCP returns text; the daemon log independently supplies the tier on refusals too.
            assert record["host"] == urlsplit(probe.url).hostname, record
            assert record["status"] == probe.status and record["tier"] == probe.tier, record
            assert record["cached"] is False, record
            if probe.name == "IPv6 HTML":
                assert record["connected_ip_version"] == 6, "MCP browser must connect over IPv6"
            if probe.status == "ok":
                assert "Status: ok" in text and f"via {probe.tier}" in text, text
                assert probe.needle in text and "page content (untrusted;" in text, text
            else:
                assert "Status: BLOCKED" in text and "Evidence:" in text, text
                assert "page content (untrusted;" not in text and record["words"] == 0, text
            logger.info(
                "PASS MCP %-9s status=%s tier=%s words=%s%s",
                probe.name,
                record["status"],
                record["tier"],
                record["words"],
                " peer=IPv6" if probe.name == "IPv6 HTML" else "",
            )
        # The local server has a sectioned guide; the live run uses the Raft paper's headings.
        first = probes[0].url
        if urlsplit(first).hostname in {"::1", "127.0.0.1", "localhost"}:
            await check_sections(session, home, urljoin(first, "/guide"))
            await check_library(session, home, urljoin(first, "/crawl/"))
            await check_map_file(session, home, urljoin(first, "/crawl/"))
        elif pdf := next((probe for probe in probes if probe.name == "PDF"), None):
            await check_sections(session, home, pdf.url)


async def check_sections(session: ClientSession, home: Path, url: str) -> None:
    """Agents map a long document, then read one section of it through the real MCP tools."""
    result = await session.call_tool("outline", {"url": url})
    outline = "\n".join(item.text for item in result.content if item.type == "text")
    (home / "checks" / "mcp-outline.txt").write_text(outline, encoding="utf-8")
    numbered = [line.split()[0] for line in outline.splitlines() if line.lstrip()[:1].isdigit()]
    assert not result.is_error and "Outline: " in outline and "2" in numbered, outline
    result = await session.call_tool("scrape", {"url": url, "section": "2"})
    text = "\n".join(item.text for item in result.content if item.type == "text")
    (home / "checks" / "mcp-section.txt").write_text(text, encoding="utf-8")
    assert "Section 2 of " in text and "page content (untrusted;" in text, text
    full = await session.call_tool("scrape", {"url": url, "max_chars": 10_000_000})
    whole = "\n".join(item.text for item in full.content if item.type == "text")
    assert len(text) < len(whole) / 2, "a section must be a small part of the document"
    missing = await session.call_tool("scrape", {"url": url, "section": "no such heading"})
    missing_text = "\n".join(item.text for item in missing.content if item.type == "text")
    assert "No section matches" in missing_text and "Sections include" in missing_text, missing_text
    logger.info("PASS MCP outline and section: %s", outline.splitlines()[-1].strip()[:60])


async def _text(session: ClientSession, tool: str, arguments: dict[str, object]) -> str:
    result = await session.call_tool(tool, arguments)
    assert not result.is_error, result
    return "\n".join(item.text for item in result.content if item.type == "text")


async def check_library(session: ClientSession, home: Path, root: str) -> None:
    """Mirror a docs subtree, find a section in it, and list it, through the real MCP tools."""
    added = await _text(session, "library_add", {"url": root, "limit": 4, "max_depth": 1})
    (home / "checks" / "mcp-library-add.txt").write_text(added, encoding="utf-8")
    assert "1 mirrors" in added and "4 pages" in added, added
    found = await _text(session, "library_search", {"query": "synthetic crawl article"})
    (home / "checks" / "mcp-library-search.txt").write_text(found, encoding="utf-8")
    # Each hit names a file and the exact lines to read.
    assert "sections for 'synthetic crawl article'" in found and ".md:" in found, found
    listed = await _text(session, "library_list", {})
    guide = home / "library" / "AGENTS.md"
    assert (
        "1 mirrors" in listed and guide.is_file() and root in guide.read_text(encoding="utf-8")
    ), listed
    logger.info("PASS MCP library add, search and list: %s", found.splitlines()[0][:70])


async def check_map_file(session: ClientSession, home: Path, root: str) -> None:
    """A large site's URL list goes to a file instead of the conversation."""
    target = home / "checks" / "map-urls.txt"
    text = await _text(session, "map", {"url": root, "save_to": str(target)})
    (home / "checks" / "mcp-map.txt").write_text(text, encoding="utf-8")
    urls = target.read_text(encoding="utf-8").split()
    assert "all saved to" in text and urls and all(u.startswith("http") for u in urls), text
    logger.info("PASS MCP map save_to: %d URLs written to a file", len(urls))


def run_checks(base: str | None) -> None:
    home = Path(tempfile.mkdtemp(prefix="hearth-product-", dir="/tmp"))
    (home / "checks").mkdir()
    # A fresh home and no inherited Hearth overrides exercise the shipped defaults.
    env = {key: value for key, value in os.environ.items() if not key.startswith("HEARTH_")}
    env["HEARTH_HOME"] = str(home)
    policy_file = home / "machine-policy.toml"
    policy_file.write_text("", encoding="utf-8")
    env["HEARTH_POLICY_FILE"] = str(policy_file)
    probes = PROBES
    if base is not None:
        env["HEARTH_POLICY_DEFAULTS__ALLOW_PRIVATE_HOSTS"] = "true"
        probes = (
            Probe("IPv6 HTML", base + "/article", "browser", "documentation examples"),
            Probe("PDF", base + "/paper.pdf", "direct", "Consensus"),
            Probe("text", base + "/notes.txt", "direct", "  exact indentation."),
            Probe("blocked", base + "/blocked", "browser", "", "blocked"),
        )
    logger.info("HEARTH_HOME=%s", home)
    try:
        if base is None:
            addresses = socket.getaddrinfo("example.com", 443, socket.AF_INET6, socket.SOCK_STREAM)
            assert addresses, "example.com must resolve over IPv6 for this check"
            logger.info("PASS IPv6 DNS: example.com has AAAA answers")
        started = command(home, env, "start", "daemon", "start")
        assert started.returncode == 0, started.stdout + started.stderr
        for probe in probes:
            check_cli(home, env, probe)
        asyncio.run(check_mcp(home, env, probes))
        if base is not None:
            check_parallel_crawl(home, env, base)
        logger.info("PASS product: 4 CLI + 4 MCP fresh scrapes through the real daemon")
    finally:
        stopped = command(home, env, "stop", "daemon", "stop")
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert not list((home / "run").glob("*.sock"))
        logger.info("PASS cleanup: daemon stopped; socket removed")
        logger.info("Product artifacts: %s", home / "checks")


def check_parallel_crawl(home: Path, env: dict[str, str], base: str) -> None:
    directory = home / "crawl"
    result = command(
        home,
        env,
        "parallel-crawl",
        "crawl",
        base + "/crawl/",
        "-o",
        str(directory),
        "--limit",
        "7",
        "--depth",
        "1",
        "--include",
        "/crawl/*",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    index = CrawlResult.model_validate_json((directory / "index.json").read_text(encoding="utf-8"))
    assert index.done and len(index.pages) == 7
    assert all(page.status == "ok" and page.words >= 50 for page in index.pages)
    assert [page.file[:3] for page in index.pages if page.file] == [f"{i:03d}" for i in range(1, 8)]
    assert 2 <= LocalProductHandler.crawl_peak <= 4, LocalProductHandler.crawl_peak
    logger.info(
        "PASS CLI parallel crawl: seven BFS files, peak server requests=%s",
        LocalProductHandler.crawl_peak,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="Use only synthetic loopback pages")
    args = parser.parse_args()
    with local_product_server() if args.local else nullcontext(None) as base:
        run_checks(base)
    if args.local:
        check_fallback(command)
        check_egress(command)


if __name__ == "__main__":
    main()
