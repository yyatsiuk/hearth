"""Crawl4AI's MCP bridge reaches its own API directly, and a run whose Crawl4AI tools got the
harness proxy's error page is invalid, never a valid run with no answer."""

import json
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from evals.capability import crawl4ai_dns, egress_proxy
from evals.capability.b3_finish import _claude
from evals.capability.b3_telemetry import harness_error, require_crawl4ai_reads
from evals.capability.containers import PROXY
from evals.capability.crawl4ai import NAME, server_plan
from evals.capability.invalid import InvalidRun

LEASE = "ab" * 16
# What every sampled Crawl4AI tool returned in benchmark 3: the bridge wraps the stock
# http.server page the egress proxy sent for the bridge's own POST.
STOCK = (
    '<!DOCTYPE HTML>\n<html lang="en">\n<head><title>Error response</title></head>\n'
    "<body><h1>Error response</h1><p>Error code: 501</p>"
    "<p>Message: Unsupported method ('POST').</p></body></html>\n"
)
BRIDGE_ERROR = json.dumps({"error": 501, "detail": STOCK})


def _env(tmp_path: Path) -> dict[str, str]:
    env = tmp_path / "crawl4ai.env"
    env.write_text("CRAWL4AI_API_TOKEN=x\n", encoding="utf-8")
    env.chmod(0o600)
    config = tmp_path / "config.yml"
    config.write_text("x: 1\n", encoding="utf-8")
    dns = tmp_path / "sitecustomize.py"
    dns.write_text("# fixture\n", encoding="utf-8")
    argv = server_plan(LEASE, env, config, f"capbench-shell-{LEASE}", dns)
    found: dict[str, str] = {}
    for index, arg in enumerate(argv):
        pair = argv[index + 1] if arg == "--env" else arg.removeprefix("--env=")
        if (arg == "--env" or arg.startswith("--env=")) and "=" in pair:
            key, _, value = pair.partition("=")
            found[key] = value
    return found


def test_sidecar_self_names_bypass_the_proxy_and_pages_keep_it(tmp_path: Path) -> None:
    env = _env(tmp_path)
    names = {"localhost", "127.0.0.1", "::1", NAME, f"{NAME}-{LEASE}"}
    assert set(env["NO_PROXY"].split(",")) == names
    assert env["no_proxy"] == env["NO_PROXY"]
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert env[key] == PROXY
    assert env["CRAWL4AI_UPSTREAM_PROXY"] == PROXY


class _Api(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = b'{"markdown": "ok"}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def servers() -> Iterator[tuple[str, str]]:
    egress_proxy.Proxy.excluded = set()
    started = [
        ThreadingHTTPServer(("127.0.0.1", 0), egress_proxy.Proxy),
        ThreadingHTTPServer(("127.0.0.1", 0), _Api),
    ]
    for server in started:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    proxy, api = (f"http://127.0.0.1:{server.server_address[1]}" for server in started)
    yield proxy, api
    for server in started:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("bypass", [True, False])
def test_bridge_post_to_its_own_api(
    tmp_path: Path, servers: tuple[str, str], monkeypatch: pytest.MonkeyPatch, bypass: bool
) -> None:
    # The bridge's call: httpx with the sidecar's environment, POST to 127.0.0.1.
    proxy, api = servers
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(key, proxy)
    for key in ("NO_PROXY", "no_proxy", "all_proxy"):
        monkeypatch.delenv(key, raising=False)
    if bypass:
        monkeypatch.setenv("NO_PROXY", _env(tmp_path)["NO_PROXY"])
    with httpx.Client(timeout=5) as client:
        reply = client.post(f"{api}/md", json={"url": "https://example.com/"})
    if bypass:
        assert reply.status_code == 200
    else:
        # The defect: the harness proxy answers the bridge's POST with its stock 501 page.
        assert reply.status_code == 501
        assert harness_error(json.dumps({"error": 501, "detail": reply.text}))


class _Blocked(Exception):
    pass


def test_self_names_are_refused_as_crawl_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NO_PROXY", _env(tmp_path)["NO_PROXY"])
    module = SimpleNamespace(
        EgressBlocked=_Blocked, PinnedTarget=lambda *parts: parts, resolve_and_pin=None
    )
    crawl4ai_dns.install(module)
    for url in (
        "http://localhost:11235/md",
        "http://127.0.0.1:11235/",
        "http://[::1]:11235/",
        "http://[0:0::1]/",
        f"http://{NAME}:11235/",
        f"https://{NAME}-{LEASE}/",
    ):
        with pytest.raises(_Blocked):
            module.resolve_and_pin(url)
    assert module.resolve_and_pin("https://docs.crawl4ai.com/a") == (
        "https",
        "docs.crawl4ai.com",
        443,
        "docs.crawl4ai.com",
    )


def _events(tool: str, content: object) -> list[dict[str, object]]:
    return [
        {
            "type": "system",
            "subtype": "init",
            "permissionMode": "auto",
            "model": "claude-sonnet-5-5",
            "mcp_servers": [{"name": "crawl4ai", "status": "connected"}],
            "tools": [tool],
            "plugins": [],
            "skills": [],
            "agents": [],
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "t0",
                        "name": tool,
                        "input": {"url": "https://example.com/a"},
                    }
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t0", "content": content}]
            },
        },
        {"type": "result", "result": "", "modelUsage": {}},
    ]


def test_harness_error_page_voids_a_crawl4ai_run() -> None:
    for content in (BRIDGE_ERROR, [{"type": "text", "text": BRIDGE_ERROR}]):
        with pytest.raises(InvalidRun, match="crawl4ai harness error") as raised:
            require_crawl4ai_reads(_events("mcp__crawl4ai__md", content))
        assert raised.value.cause == "harness"
    with pytest.raises(InvalidRun, match="crawl4ai harness error"):
        _claude("cc_crawl4ai", _events("mcp__crawl4ai__crawl", BRIDGE_ERROR), "Read x.")


def test_refused_public_url_means_the_dns_patch_did_not_load() -> None:
    refused = json.dumps(
        {"error": 400, "detail": '{"detail":"URL blocked (SSRF protection): URL blocked"}'}
    )
    with pytest.raises(InvalidRun, match="crawl4ai harness error"):
        require_crawl4ai_reads(_events("mcp__crawl4ai__md", refused))
    # The sidecar's own names are refused on purpose; that is the agent's call, not ours.
    for url in ("http://localhost:11235/", f"http://{NAME}-{LEASE}/", "http://[::1]/"):
        assert not harness_error(refused, {"url": url})
    assert harness_error(refused, {"urls": ["https://example.com/a", "https://example.org/"]})


def test_patch_loads_from_the_server_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # sitecustomize runs before /app is on sys.path; the patch must still replace the pin.
    (tmp_path / "egress_broker.py").write_text(
        "class EgressBlocked(Exception):\n    pass\n"
        "def PinnedTarget(*parts):\n    return parts\n"
        "def resolve_and_pin(url):\n    raise EgressBlocked()\n",
        encoding="utf-8",
    )
    monkeypatch.delitem(sys.modules, "egress_broker", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    path = list(sys.path)
    crawl4ai_dns._install_if_present(str(tmp_path))
    try:
        broker = sys.modules["egress_broker"]
        assert broker.resolve_and_pin("https://example.com/")[1] == "example.com"
        assert sys.path == path
    finally:
        sys.modules.pop("egress_broker", None)


def test_pages_and_other_tools_are_not_harness_errors() -> None:
    # A page that quotes the error, a site error the bridge passes on, and another tool.
    require_crawl4ai_reads(_events("mcp__crawl4ai__md", f"# Python errors\n{STOCK}"))
    require_crawl4ai_reads(_events("mcp__crawl4ai__md", json.dumps({"error": 500, "detail": "x"})))
    require_crawl4ai_reads(_events("mcp__other__md", BRIDGE_ERROR))
    assert not harness_error("not json")
