"""Crawl4AI joins the run's shell network with its shipped config (simulate_user on)."""

import re
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from evals.capability import crawl4ai_ready
from evals.capability.crawl4ai import (
    IMAGE,
    NAME,
    mcp_server,
    remove_plan,
    running,
    server_plan,
    shipped_argv,
    without_simulate_user,
    write_config,
)
from evals.capability.invalid import InvalidRun

SHIPPED = "crawler:\n  base_config:\n    simulate_user: true\n    magic: false\n"
LEASE = "ab" * 16
SIDECAR = f"{NAME}-{LEASE}"


def test_probe_retries_refusal_and_waits_for_an_mcp_event(monkeypatch: pytest.MonkeyPatch) -> None:
    sock = Mock()
    stream = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream; charset=utf-8\r\n\r\n"
    sock.makefile.side_effect = [
        BytesIO(stream + b": ping\r\n\r\n"),
        BytesIO(stream + b"event: endpoint\r\ndata: /mcp/messages/?session_id=test\r\n\r\n"),
    ]
    monkeypatch.setenv("CRAWL4AI_API_TOKEN", "fixture")
    monkeypatch.setattr(
        "socket.create_connection", Mock(side_effect=[ConnectionRefusedError(), sock, sock])
    )
    monkeypatch.setattr(crawl4ai_ready.time, "sleep", lambda _: None)

    assert crawl4ai_ready.wait_for_mcp(11235, "/mcp/sse", 5)
    assert sock.sendall.call_count == 2
    request = sock.sendall.call_args.args[0]
    assert request.startswith(b"GET /mcp/sse HTTP/")
    assert b"Authorization: Bearer fixture\r\n" in request


def test_only_simulate_user_changes_and_the_diff_records_it(tmp_path):
    patched, diff = without_simulate_user(SHIPPED)
    assert patched == "crawler:\n  base_config:\n    simulate_user: false\n    magic: false\n"
    assert "-    simulate_user: true\n" in diff
    assert "+    simulate_user: false\n" in diff
    try:
        without_simulate_user("simulate_user: false\n")
    except ValueError as exc:
        assert "simulate_user" in str(exc)
    else:
        raise AssertionError("missing simulate_user must fail")


def test_running_waits_for_mcp_before_yield_and_removes_the_sidecar(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def fake(*args: str) -> str:
        calls.append(args)
        if args[0] == "run":
            return SHIPPED
        if args[:2] == ("exec", SIDECAR):
            assert calls[-2] == ("start", SIDECAR)
            assert "/mcp/sse" in args
            return "ready"
        return ""

    network = f"capbench-shell-{LEASE}"
    with running(LEASE, tmp_path, network, run=fake) as token:
        assert calls[-1][:2] == ("exec", SIDECAR)
        assert re.fullmatch(r"[a-f0-9]{32}", token)
        assert all(token not in " ".join(args) for args in calls)
        assert (tmp_path / "crawl4ai-config.diff").read_text(encoding="utf-8") == ""
    assert calls[-1] == ("rm", "--force", "--volumes", SIDECAR)


def test_mcp_timeout_is_a_harness_failure_and_removes_the_sidecar(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []

    def fake(*args: str) -> str:
        calls.append(args)
        if args[0] == "run":
            return SHIPPED
        return "timeout" if args[0] == "exec" else ""

    with (
        pytest.raises(InvalidRun, match=r"Crawl4AI MCP.*timed out") as raised,
        running(LEASE, tmp_path, f"capbench-shell-{LEASE}", run=fake),
    ):
        pytest.fail("Claude must not start without its MCP server")
    assert raised.value.cause == "harness"
    assert calls[-1] == ("rm", "--force", "--volumes", SIDECAR)


def test_sidecar_uses_the_pinned_image_token_and_sse_path(tmp_path):
    token = "cd" * 16
    config = tmp_path / "crawl4ai-config.yml"
    config.write_text("simulate_user: false\n", encoding="utf-8")
    env = tmp_path / "crawl4ai.env"
    env.write_text(f"CRAWL4AI_API_TOKEN={token}\n", encoding="utf-8")
    env.chmod(0o600)
    dns = tmp_path / "sitecustomize.py"
    dns.write_text("# fixture\n", encoding="utf-8")
    network = f"capbench-shell-{LEASE}"
    argv = server_plan(LEASE, env, config, network, dns)
    joined = " ".join(argv)
    assert argv[0] == "docker"
    assert argv[argv.index("--name") + 1] == SIDECAR
    assert argv[argv.index("--network-alias") + 1] == NAME
    assert IMAGE in argv
    assert network in argv
    assert token not in argv and token not in joined
    assert "--env-file" in argv and str(env) in argv
    assert f"type=bind,src={config},dst=/app/config.yml,readonly" in argv
    assert "sitecustomize.py" in joined
    assert "docker pull" not in " ".join(argv)
    server = mcp_server(token)
    assert server["url"] == "http://capbench-crawl4ai:11235/mcp/sse"
    assert server["headers"] == {"Authorization": f"Bearer {token}"}
    assert token not in " ".join(remove_plan(LEASE))
    reader = shipped_argv(LEASE)
    assert reader[reader.index("--name") + 1] == f"{NAME}-config-{LEASE}"
    read = " ".join(reader)
    assert IMAGE in read and "/app/config.yml" in read and "pull" not in read


def test_the_shipped_config_is_mounted_unchanged(tmp_path):
    # Owner decision 2026-12-14: rivals run at their shipped defaults, so simulate_user stays on.
    path = write_config(SHIPPED, tmp_path)
    assert path.read_text(encoding="utf-8") == SHIPPED
    assert (tmp_path / "crawl4ai-config.diff").read_text(encoding="utf-8") == ""
