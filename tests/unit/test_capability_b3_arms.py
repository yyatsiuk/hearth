"""Benchmark 3 arm vectors. Benchmark 1's five arms are pinned in the golden fixture."""

import json
from pathlib import Path

import pytest
from evals.capability.commands import (
    B3_ARMS,
    Pins,
    command,
    extension_argv,
    extension_env,
    grok_approval_label,
    hearth_stdio,
    write_grok_mcp,
)
from evals.capability.grok import MODEL
from evals.capability.isolation import SONNET

IMAGE = "sha256:" + "ab" * 32
TOKEN = "cd" * 16
PINS = Pins(
    "example-model",
    "low",
    IMAGE,
    network="capbench-shell-" + TOKEN,
    mcp_url="http://capbench-mcp:44123/mcp",
    mcp_token="ef" * 16,
    wigolo_image="sha256:" + "ef" * 32,
    playwright_image="sha256:" + "12" * 32,
    tavily_image="sha256:" + "34" * 32,
    pagesift_image="sha256:" + "56" * 32,
    mcp_config="/secrets/crawl4ai-mcp.json",
    mcp_env="/secrets/crawl4ai.env",
)
RUNTIME = Path("/bench/runtime")
HOME = Path("/bench/home")
PROMPT = "Read the page."


def _argv(arm: str, pins: Pins = PINS, shared: Path | None = None) -> list[str]:
    return command(arm, RUNTIME, HOME, pins, PROMPT, shared)


def test_new_names_do_not_replace_benchmark_1():
    assert "cc_hearth" not in B3_ARMS and "cc_shell" not in B3_ARMS
    assert "cx_hearth" not in B3_ARMS and len(B3_ARMS) == 15


@pytest.mark.parametrize("arm", [name for name in B3_ARMS if name.startswith("cc_")])
def test_claude_arms_use_auto_mode_in_the_benchmark_container(arm, monkeypatch):
    monkeypatch.setattr(
        "evals.capability.commands.machine_policy", lambda: Path("/policy/policy.toml")
    )
    argv = _argv(arm)
    assert argv[0] == "docker"
    assert "--permission-mode" in argv and argv[argv.index("--permission-mode") + 1] == "auto"
    tools = argv[argv.index("--tools") + 1]
    assert tools == ("default" if arm in DEFAULT_TOOLS else "Read")
    assert "--max-turns" in argv and argv[argv.index("--max-turns") + 1] == "25"
    assert SONNET in argv
    assert argv[-1] == PROMPT
    assert "--allowedTools" not in argv or argv[argv.index("--allowedTools") + 1].startswith(
        "mcp__"
    )
    assert "dontAsk" not in argv
    if arm == "cc_default":
        assert "--allowedTools" not in argv and "--mcp-config" not in argv
    if arm == "cc_wigolo":
        assert PINS.wigolo_image in argv
        config = json.loads(argv[argv.index("--mcp-config") + 1])
        assert config["mcpServers"]["wigolo"]["env"] == {
            "WIGOLO_STEALTH": "auto",  # its shipped default (owner, 2026-12-14)
            "WIGOLO_TLS_TIER": "off",
            "PROXY_URL": "http://capbench-egress:3128",
            "USE_PROXY": "true",
        }
    if arm == "cc_playwright":
        assert PINS.playwright_image in argv
    if arm == "cc_crawl4ai":
        assert PINS.mcp_token not in argv and PINS.mcp_token not in " ".join(argv)
        assert argv[argv.index("--mcp-config") + 1] == "/run/secrets/crawl4ai-mcp.json"
        assert "--env-file" in argv


# Arms that keep Claude Code's built-in tools; every other Claude arm gets Read only.
DEFAULT_TOOLS = frozenset({"cc_default", "cc_hearth_added", "cc_hearth_installed"})


def _comparable(argv: list[str]) -> list[str]:
    """MCP config, the image id and the harness NO_PROXY route are not the model."""
    out: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in {
            "--allowedTools",
            "--disallowedTools",
            "--mcp-config",
            "--env-file",
            "--mount",
            "--tools",
        }:
            index += 2
            continue
        if arg.startswith(("--env=NO_PROXY=", "--env=no_proxy=")):
            index += 1
            continue
        out.append("IMAGE" if arg.startswith("sha256:") else arg)
        index += 1
    return out


def test_claude_arms_share_model_prompt_turns_and_budget(monkeypatch):
    monkeypatch.setattr(
        "evals.capability.commands.machine_policy", lambda: Path("/policy/policy.toml")
    )
    base = _comparable(_argv("cc_default"))
    for arm in B3_ARMS:
        if arm.startswith("cc_"):
            assert _comparable(_argv(arm)) == base


def test_hearth_added_keeps_default_tools_and_the_connected_hearth_command() -> None:
    added = _argv("cc_hearth_added")
    hearth = _argv("cc_hearth3")
    tools = hearth.index("--tools") + 1
    assert hearth[tools] == "Read"
    assert added == [*hearth[:tools], "default", *hearth[tools + 1 :]]
    assert added[added.index("--allowedTools") + 1] == "mcp__hearth__*"
    assert json.loads(added[added.index("--mcp-config") + 1]) == {
        "mcpServers": {"hearth": {"type": "http", "url": PINS.mcp_url}}
    }


def test_hearth_installed_is_hearth_added_as_hearth_public_is_hearth3() -> None:
    # Same container argv; the connected browser is a bridge setting (b3_services).
    assert _argv("cc_hearth_installed") == _argv("cc_hearth_added")
    assert _argv("cc_hearth_public") == _argv("cc_hearth3")


def test_hearth_bridge_env_is_any_site_or_public(monkeypatch):
    monkeypatch.setattr(
        "evals.capability.commands.machine_policy", lambda: Path("/policy/policy.toml")
    )
    connected = hearth_stdio(RUNTIME, HOME, connected=True).env
    public = hearth_stdio(RUNTIME, HOME, connected=False).env
    assert connected["HEARTH_CONNECTED_BROWSER__ALLOW_MCP"] == "true"
    assert json.loads(connected["HEARTH_CONNECTED_ANY_SITE"]) == {"enabled": True}
    assert public["HEARTH_CONNECTED_BROWSER__ALLOW_MCP"] == "false"
    assert json.loads(public["HEARTH_CONNECTED_ANY_SITE"]) == {"enabled": False}
    assert connected["HEARTH_HOME"] == str(HOME)
    for arm in ("cc_hearth3", "cc_hearth_added", "cc_hearth_public", "cc_hearth_installed"):
        argv = _argv(arm)
        assert "http://capbench-mcp:44123/mcp" in argv[argv.index("--mcp-config") + 1]


def test_playwright_extension_token_stays_out_of_argv(tmp_path, monkeypatch):
    secret = "fixture-extension-token"
    token_file = tmp_path / "token"
    token_file.write_text(secret + "\n", encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_PLAYWRIGHT_EXTENSION_TOKEN_FILE", str(token_file))
    argv = extension_argv("Profile 1")
    env = extension_env()
    assert secret not in argv and secret not in " ".join(argv)
    assert "--port" not in argv
    assert "--extension" in argv and "--profile-dir-name" in argv
    assert argv[argv.index("--profile-dir-name") + 1] == "Profile 1"
    assert "capbench-mcp" in " ".join(argv) and "--background" in argv
    assert env == {"PLAYWRIGHT_MCP_EXTENSION_TOKEN": secret}
    docker = _argv("cc_playwright_ext")
    assert secret not in docker


def test_grok_arms_use_the_pinned_binary_and_label_the_approval_mode(tmp_path):
    default = _argv("gk_default", shared=tmp_path)
    hearth = _argv("gk_hearth", shared=tmp_path)
    assert default[:8] == [
        default[0],
        "agent",
        "--print",
        "--output-format",
        "stream-json",
        "--trust",
        "--sandbox",
        "enabled",
    ]
    assert "--model" in default and MODEL in default
    assert "--auto-review" in default and "--force" not in default
    assert "--approve-mcps" in hearth and "--force" not in hearth
    assert PROMPT not in default
    forced = _argv(
        "gk_default",
        Pins(PINS.model, PINS.effort, PINS.image, grok_approval="force"),
        tmp_path,
    )
    assert "--force" in forced and "--auto-review" not in forced
    assert grok_approval_label(PINS) == "auto-review"
    forced_pins = Pins(PINS.model, PINS.effort, PINS.image, grok_approval="force")
    assert grok_approval_label(forced_pins) == "every prompt approved"
    write_grok_mcp(tmp_path, RUNTIME, HOME)
    saved = json.loads((tmp_path / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
    assert saved["mcpServers"]["hearth"]["args"] == ["mcp", "--tools", "core"]
    assert saved["mcpServers"]["hearth"]["env"]["HEARTH_CONNECTED_BROWSER__ALLOW_MCP"] == "true"


def test_codex_default_is_the_memo_command_and_hearth_is_added(monkeypatch):
    monkeypatch.setattr(
        "evals.capability.commands.machine_policy", lambda: Path("/policy/policy.toml")
    )
    default = _argv("cx_default")
    assert default[:6] == [
        default[0],
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--ephemeral",
        "--skip-git-repo-check",
    ]
    assert "--json" in default and "-m" in default and default[-1] == PROMPT
    assert "shell_tool" not in default and "model_reasoning_effort" not in " ".join(default)
    hearth = _argv("cx_hearth3")
    joined = " ".join(hearth)
    assert 'default_tools_approval_mode="approve"' in joined
    assert "HEARTH_CONNECTED_BROWSER__ALLOW_MCP" in joined
    assert '"true"' in joined


@pytest.mark.parametrize("connected", [True, False])
def test_hearth_settings_accept_the_bridge_env(connected, monkeypatch, tmp_path):
    """The daemon starts only if hearth's own Settings accept the arm's environment."""
    from hearth.config import Settings  # noqa: PLC0415

    monkeypatch.setattr(
        "evals.capability.commands.machine_policy", lambda: Path("/policy/policy.toml")
    )
    env = hearth_stdio(RUNTIME, HOME, connected=connected).env
    monkeypatch.setenv("HEARTH_HOME", str(tmp_path))
    for key in ("HEARTH_CONNECTED_BROWSER__ALLOW_MCP", "HEARTH_CONNECTED_ANY_SITE"):
        monkeypatch.setenv(key, env[key])
    settings = Settings()
    assert settings.connected_any_site.enabled is connected
    assert settings.connected_browser.allow_mcp is connected
