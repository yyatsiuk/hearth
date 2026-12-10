"""Crawl4AI joins the run's shell network with simulate_user forced off."""

import re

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

SHIPPED = "crawler:\n  base_config:\n    simulate_user: true\n    magic: false\n"
LEASE = "ab" * 16


def test_only_simulate_user_changes_and_the_diff_records_it(tmp_path):
    patched, diff = without_simulate_user(SHIPPED)
    assert patched == "crawler:\n  base_config:\n    simulate_user: false\n    magic: false\n"
    assert "-    simulate_user: true\n" in diff
    assert "+    simulate_user: false\n" in diff
    path = write_config(SHIPPED, tmp_path)
    assert path.read_text() == patched
    assert (tmp_path / "crawl4ai-config.diff").read_text() == diff
    try:
        without_simulate_user("simulate_user: false\n")
    except ValueError as exc:
        assert "simulate_user" in str(exc)
    else:
        raise AssertionError("missing simulate_user must fail")


def test_running_removes_the_sidecar_after_the_block(tmp_path):
    calls: list[tuple[str, ...]] = []

    def fake(*args: str) -> str:
        calls.append(args)
        if args[-1:] == ("-c",) or (len(args) >= 2 and args[-2] == "-c"):
            return SHIPPED
        return ""

    network = f"capbench-shell-{LEASE}"
    with running(LEASE, tmp_path, network, run=fake) as token:
        assert re.fullmatch(r"[a-f0-9]{32}", token)
        assert (tmp_path / "crawl4ai-config.diff").read_text()
    assert calls[-1] == ("rm", "--force", "--volumes", NAME)
    assert any(args[0] == "start" for args in calls)


def test_sidecar_uses_the_pinned_image_token_and_sse_path(tmp_path):
    token = "cd" * 16
    config = tmp_path / "crawl4ai-config.yml"
    config.write_text("simulate_user: false\n")
    env = tmp_path / "crawl4ai.env"
    env.write_text(f"CRAWL4AI_API_TOKEN={token}\n")
    env.chmod(0o600)
    dns = tmp_path / "sitecustomize.py"
    dns.write_text("# fixture\n")
    network = f"capbench-shell-{LEASE}"
    argv = server_plan(LEASE, env, config, network, dns)
    joined = " ".join(argv)
    assert argv[0] == "docker"
    assert NAME in argv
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
    assert token not in " ".join(remove_plan())
    read = " ".join(shipped_argv(LEASE))
    assert IMAGE in read and "/app/config.yml" in read and "pull" not in read
