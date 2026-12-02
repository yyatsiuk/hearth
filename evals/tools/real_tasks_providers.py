"""Frozen comparison tools, their source boundaries and Tavily's credit meter."""

from __future__ import annotations

import json
import logging
import re
import sys
from collections.abc import Iterator
from http.client import HTTPSConnection
from pathlib import Path
from typing import Any

HEARTH_ARMS = {"hearth": "all", "hearth-research": "research"}
ALLOWED = {
    "hearth": ["mcp__hearth"],
    "hearth-research": ["mcp__hearth"],
    "builtin": ["WebSearch", "WebFetch"],
    "tavily": ["mcp__tavily__tavily_search", "mcp__tavily__tavily_extract"],
    "ddg": ["mcp__ddg__search", "mcp__fetch__fetch"],
}
DENIED = {
    "tavily": ["mcp__tavily__tavily_" + t for t in ("map", "crawl", "research")],
    "ddg": ["mcp__ddg__fetch_content", "mcp__ddg__expand_link"],
}


def rival_config(arm: str, key_file: Path, directory: Path) -> Path:
    if arm == "tavily":
        if not key_file.is_file():
            raise ValueError("Supply the existing Tavily key file")
        # Only the spawned server receives the credential. The config and argv hold a path.
        servers = {
            "tavily": {
                "command": sys.executable,
                "args": [
                    str(Path(__file__).with_name("real_tasks_tavily.py").resolve()),
                    str(key_file),
                ],
            }
        }
    elif arm == "builtin":
        servers = {}
    elif arm == "ddg":
        servers = {
            "ddg": {
                "command": "uvx",
                "args": [
                    "--offline",
                    "--from",
                    "duckduckgo-mcp-server==0.7.0",
                    "duckduckgo-mcp-server",
                    "--ref-url-threshold",
                    "0",
                ],
            },
            "fetch": {
                "command": "uvx",
                "args": ["--offline", "--from", "mcp-server-fetch==2026.11.18", "mcp-server-fetch"],
            },
        }
    else:
        raise ValueError(f"Unknown rival {arm}")
    config = directory / "mcp.json"
    config.write_text(json.dumps({"mcpServers": servers}))
    return config


def tavily_meter(key_file: Path) -> dict[str, Any]:
    # An account snapshot discloses only numeric billing counters and the plan name.
    conn = HTTPSConnection("api.tavily.com", timeout=15)
    try:
        conn.request(
            "GET", "/usage", headers={"Authorization": "Bearer " + key_file.read_text().strip()}
        )
        response = conn.getresponse()
        if response.status != 200:
            logging.warning("Tavily usage unavailable (HTTP %s)", response.status)
            return {"error": f"HTTP {response.status}"}
        data = json.load(response)
    except (OSError, ValueError) as exc:
        logging.warning("Tavily usage unavailable (%s)", type(exc).__name__)
        return {"error": type(exc).__name__}
    finally:
        conn.close()
    return {
        "key_usage": data["key"]["usage"],
        **{
            k: data["account"].get(k)
            for k in ("plan_usage", "plan_limit", "paygo_usage", "current_plan")
        },
    }


def rival_sources(call: dict[str, Any]) -> Iterator[tuple[str, str, str]]:
    """Yield URL, agent-visible source section and body, omitting unattributed answers."""
    if call.get("error"):
        return
    reply = call["reply"]
    if call["tool"] == "WebFetch":
        if url := call.get("fetched_url"):
            yield url, f"URL: {url}\n{reply}", reply
        return
    if call["tool"] == "WebSearch":
        # The CLI labels each result title with its URL. The free-form synthesis is separate.
        for link in call.get("search_links", []):
            url, title = link["url"], link["title"]
            yield url, f"URL: {url}\n{title}", title
        return
    if call["tool"] == "mcp__fetch__fetch":
        match = re.search(r"(?m)^Contents of (https?://\S+):\n", reply)
        if match:
            yield match[1], reply[match.start() :], reply[match.end() :]
        return
    if call["tool"] == "mcp__ddg__search":
        # The installed FastMCP server wraps its return string in a structured result.
        if reply.startswith("{"):
            try:
                result = json.loads(reply)
            except ValueError:
                return
            if not isinstance(result, dict) or not isinstance(result.get("result"), str):
                return
            reply = result["result"]
        pattern = r"(?m)^\d+\. [^\n]+\n   URL: (https?://\S+)\n   Summary: "
    else:
        # tavily-mcp 0.2.22 writes Title, optional ID, URL, Content and optional Raw Content.
        reply = reply.partition("Detailed Results:\n")[2].partition("\nImages:\n")[0]
        pattern = r"(?m)^Title: [^\n]*(?:\n(?!Title: |URL: |Content: )[^\n]*)*\nURL: (https?://\S+)\nContent: "
    headers = list(re.finditer(pattern, reply))
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(reply)
        body = reply[header.end() : end].strip()
        yield (
            header[1],
            reply[header.start() : end].strip(),
            body.partition("Raw Content: ")[2] or body,
        )
