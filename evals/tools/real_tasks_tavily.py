"""Relay the installed Tavily MCP server, rejecting local filenames before the network."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOCAL_PATH = re.compile(
    r"(?:^|[\s\"'(=])(?:~[/\\]|/(?:Users|home|private|tmp|Volumes|mnt|var)/|[A-Za-z]:[/\\])"
    r"|file://|\.hearth[/\\]ranking|\.claude[/\\]projects",
    re.IGNORECASE,
)


def public_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        u = urlsplit(value)
        # Tavily also accepts publisher addresses such as arxiv.org/abs/1706.03762.
        # Classify those as HTTPS without altering the argument sent to its server.
        if not u.scheme and not value.startswith(("/", "\\")):
            u = urlsplit("https://" + value)
        host = (u.hostname or "").lower().rstrip(".")
        if u.scheme not in ("https", "http") or u.username is not None or u.password is not None:
            return False
        try:
            address = ipaddress.ip_address(host)
            return address.is_global and not address.is_multicast
        except ValueError:
            if not re.fullmatch(
                r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+", host.encode("idna").decode("ascii")
            ):
                return False
            return not host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
    except (ValueError, UnicodeError):
        return False


def rejected(request: dict[str, Any]) -> bool:
    if request.get("method") != "tools/call":
        return False
    params = request.get("params", {})
    args = params.get("arguments", {})
    if not isinstance(args, dict) or LOCAL_PATH.search(json.dumps(args, ensure_ascii=False)):
        return True
    if params.get("name") == "tavily_search":
        return False
    urls = args.get("urls")
    return params.get("name") != "tavily_extract" or not (
        isinstance(urls, list) and urls and all(public_url(u) for u in urls)
    )


def serve(key_file: Path) -> None:
    env = {**os.environ, "TAVILY_API_KEY": key_file.read_text().strip()}
    if not env["TAVILY_API_KEY"]:
        raise ValueError("Tavily credential is empty")
    with subprocess.Popen(
        ["npx", "--offline", "--yes", "tavily-mcp@0.2.22"],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as server:
        assert server.stdin is not None and server.stdout is not None
        replies = server.stdout
        output_lock = threading.Lock()

        def send(line: bytes) -> None:
            with output_lock:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()

        def forward_replies() -> None:
            for line in replies:
                send(line)

        reader = threading.Thread(target=forward_replies)
        reader.start()
        try:
            for line in sys.stdin.buffer:
                request = json.loads(line)
                if rejected(request):
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": "Only public web queries and publisher URLs are supported.",
                            }
                        ],
                        "isError": True,
                    }
                    send(
                        json.dumps(
                            {"jsonrpc": "2.0", "id": request["id"], "result": result}
                        ).encode()
                        + b"\n"
                    )
                else:
                    server.stdin.write(line)
                    server.stdin.flush()
        finally:
            server.stdin.close()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            reader.join()


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
