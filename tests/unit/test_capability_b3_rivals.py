"""The Tavily and PageSift reader arms: argv, key handling, and the guards that void a run
whose rival tool failed because of the harness or the provider account."""

import json
import stat
from pathlib import Path

import pytest
from evals.capability import b3_runner, b3_setup, container_lease, grade
from evals.capability.b3_finish import _claude
from evals.capability.b3_plan import BenchTask
from evals.capability.b3_rivals import (
    TAVILY_CONFIG,
    pagesift_error,
    rival_summary,
    tavily_error,
    tavily_files,
)
from evals.capability.b3_runner import Job, run_task
from evals.capability.commands import Pins, command
from evals.capability.containers import PROXY
from evals.capability.invalid import InvalidRun
from evals.capability.runtime import load_pins
from evals.capability.tasks import read_jsonl
from evals.capability.tasks_progress import file_digest

from tests.support.platform import posix_modes

KEY = "tvly-fixture-0123456789abcdef"
PINS = Pins(
    "example-model",
    "low",
    "sha256:" + "ab" * 32,
    network="capbench-shell-" + "cd" * 16,
    tavily_image="sha256:" + "34" * 32,
    pagesift_image="sha256:" + "56" * 32,
)
DOCS = "\nDocumentation: https://docs.tavily.com/documentation/api-reference/endpoint/search"


def _events(tool: str, *replies: object, server: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = [
        {
            "type": "system",
            "subtype": "init",
            "permissionMode": "auto",
            "model": "claude-sonnet-5-5",
            "mcp_servers": [{"name": server, "status": "connected"}],
            "tools": [tool],
            "plugins": [],
            "skills": [],
            "agents": [],
        }
    ]
    for index, reply in enumerate(replies):
        use = {"type": "tool_use", "id": f"t{index}", "name": tool, "input": {"query": "q"}}
        result = {"type": "tool_result", "tool_use_id": f"t{index}", "content": reply}
        events.append({"type": "assistant", "message": {"content": [use]}})
        events.append({"type": "user", "message": {"content": [result]}})
    events.append({"type": "result", "result": "", "modelUsage": {}})
    return events


def _tavily(*replies: object) -> list[dict[str, object]]:
    return _events("mcp__tavily__tavily_search", *replies, server="tavily")


def _pagesift(*replies: object) -> list[dict[str, object]]:
    return _events("mcp__pagesift__pagesift_scrape", *replies, server="pagesift")


# --- argv and key ------------------------------------------------------------------------


def test_tavily_argv_holds_no_key_and_lists_only_search_and_extract(tmp_path: Path) -> None:
    pins = Pins(**{**PINS.__dict__, "mcp_config": str(tmp_path / "c.json"), "mcp_env": "/k.key"})
    argv = command("cc_tavily", Path("/r"), Path("/h"), pins, "q", None)
    assert KEY not in " ".join(argv) and PINS.tavily_image in argv
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    assert allowed == ["mcp__tavily__tavily_search", "mcp__tavily__tavily_extract"]
    denied = argv[argv.index("--disallowedTools") + 1]
    assert {"crawl", "map", "research"} == {name.rsplit("_", 1)[1] for name in denied.split(",")}
    assert argv[argv.index("--mcp-config") + 1] == TAVILY_CONFIG
    assert "type=bind,src=/k.key,dst=/run/secrets/tavily.key,readonly" in argv
    assert "--env-file" not in argv
    assert argv[argv.index("--tools") + 1] == "Read"


def test_pagesift_runs_the_quick_start_server_through_the_proxy() -> None:
    argv = command("cc_pagesift", Path("/r"), Path("/h"), PINS, "q", None)
    config = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]
    assert config == {
        "pagesift": {
            "command": "pagesift",
            "args": ["mcp"],
            "env": dict.fromkeys(("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"), PROXY),
        }
    }
    assert argv[argv.index("--allowedTools") + 1] == "mcp__pagesift__*"
    assert PINS.pagesift_image in argv and argv[argv.index("--tools") + 1] == "Read"


@posix_modes
def test_key_reaches_only_a_private_env_file_that_is_deleted_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = tmp_path / "tavily.key"
    key.write_text(KEY + "\n", encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_TAVILY_KEY_FILE", str(key))
    with tavily_files(tmp_path / "work") as (env, config):
        assert env.read_text(encoding="utf-8") == f"{KEY}\n"
        assert stat.S_IMODE(env.stat().st_mode) == 0o600
        assert KEY not in config.read_text(encoding="utf-8")
        server = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["tavily"]
        # It refuses to start keyless: tavily-mcp with no key uses the anonymous quota.
        assert server["command"] == "sh" and "test -s /run/secrets/tavily.key" in server["args"][1]
        assert server["args"][1].endswith("exec tavily-mcp")
    assert not env.exists() and config.exists()


@pytest.mark.parametrize("value", ["", "not one key\nsecond line"])
def test_empty_or_odd_key_file_is_a_setup_failure_that_never_echoes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    key = tmp_path / "tavily.key"
    key.write_text(value, encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_TAVILY_KEY_FILE", str(key))
    with pytest.raises(InvalidRun) as raised, tavily_files(tmp_path / "work"):
        pass
    assert value.strip() == "" or value not in raised.value.reason


# --- error classification ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ('Tavily API error: {"error":"Unauthorized: missing or invalid API key."}', "auth"),
        (
            'Tavily API error: {"error":"This request exceeds your plan\'s set usage limit."}',
            "credits",
        ),
        ("Tavily API error: Request failed with status code 402", "credits"),
        ("Tavily API error: Request failed with status code 432", "credits"),
        ('Tavily API error: {"error":"Too many requests"}', "rate_limit"),
        ("Tavily API error: Request failed with status code 429", "rate_limit"),
        ("Tavily API error: Request failed with status code 401", "auth"),
        ("Tavily API error: getaddrinfo EAI_AGAIN api.tavily.com", "dns"),
        ("Tavily API error: Request failed with status code 501", "proxy"),
        ("Tavily API error: connect ECONNREFUSED 10.213.4.2:3128", "proxy"),
        ("Tavily API error: Request failed with status code 400", None),
        ('Tavily API error: {"error":"Invalid search depth"}', None),
        ("Detailed Results:\nTitle: x\nURL: https://example.com/\nContent: credits", None),
    ],
)
def test_tavily_errors_are_typed(text: str, kind: str | None) -> None:
    assert tavily_error(text + DOCS) == kind


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("DNS_FAILURE: DNS lookup failed: example.com: Temporary failure", "dns"),
        (
            "NETWORK_ERROR: network error: error sending request: client error (Connect): "
            "tunnel error: failed to create underlying connection: Connection refused",
            "proxy",
        ),
        ("NETWORK_ERROR: client error (Connect): tunnel error: unsuccessful", "tunnel_refused"),
        ("HTTP_ERROR: 404 Not Found", None),
        ("ROBOTS_DISALLOWED: robots.txt disallows this URL", None),
        ("# Example Domain URL: https://example.com/", None),
    ],
)
def test_pagesift_errors_are_typed(text: str, kind: str | None) -> None:
    assert pagesift_error(text) == kind


# --- guards: each one fails if the runner stops calling it ---------------------------------


@pytest.mark.parametrize(
    ("reply", "cause"),
    [
        (
            'Tavily API error: {"error":"This request exceeds your plan\'s set usage limit."}',
            "vendor",
        ),
        ("Tavily API error: Request failed with status code 402", "vendor"),
        ("Tavily API error: Request failed with status code 429", "vendor"),
        ('Tavily API error: {"error":"Unauthorized: missing or invalid API key."}', "vendor"),
        ("Tavily API error: Request failed with status code 501", "harness"),
        ("Tavily API error: getaddrinfo ENOTFOUND api.tavily.com", "harness"),
    ],
)
def test_tavily_account_or_harness_error_voids_the_run(reply: str, cause: str) -> None:
    good = "Detailed Results:\nTitle: x\nURL: https://example.com/\nContent: y"
    for content in (reply + DOCS, [{"type": "text", "text": reply + DOCS}]):
        with pytest.raises(InvalidRun) as raised:
            _claude("cc_tavily", _tavily(good, content), "Read x.")
        assert raised.value.cause == cause


def test_tavily_agent_argument_error_is_scored() -> None:
    data = _claude("cc_tavily", _tavily('Tavily API error: {"error":"bad depth"}' + DOCS), "x")
    assert data["rival_calls"] == 1 and data["rival_content"] == 0
    assert data["rival_errors"] == {"tool_error": 1}


@pytest.mark.parametrize(
    "reply",
    [
        "DNS_FAILURE: DNS lookup failed: example.com: Temporary failure in name resolution",
        "NETWORK_ERROR: network error: client error (Connect): tunnel error: failed to create "
        "underlying connection: tcp connect error: Connection refused (os error 111)",
    ],
)
def test_pagesift_proxy_or_dns_error_voids_the_run(reply: str) -> None:
    with pytest.raises(InvalidRun, match="cc_pagesift harness error") as raised:
        _claude("cc_pagesift", _pagesift("# Example\nbody", reply), "Read x.")
    assert raised.value.cause == "harness"


def test_pagesift_refused_tunnel_voids_only_when_every_call_was_refused() -> None:
    refused = "NETWORK_ERROR: client error (Connect): tunnel error: unsuccessful"
    data = _claude("cc_pagesift", _pagesift("# Example\nbody", refused), "Read x.")
    assert data["rival_errors"] == {"tunnel_refused": 1} and data["rival_content"] == 1
    with pytest.raises(InvalidRun, match="every call refused"):
        _claude("cc_pagesift", _pagesift(refused, refused), "Read x.")


def test_summary_counts_calls_content_and_errors_only() -> None:
    robots = "ROBOTS_DISALLOWED: robots.txt disallows this URL"
    events = _pagesift("# Page\nbody", "DNS_FAILURE: x", "", robots)
    assert rival_summary(events, "cc_pagesift") == {
        "rival_calls": 4,
        "rival_content": 1,
        "rival_errors": {"dns": 1, "robots_disallowed": 1},
    }


# --- a Tavily account limit pauses Tavily only -----------------------------------------------


def test_tavily_limit_pauses_only_tavily_and_a_claude_limit_pauses_it_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAPBENCH_CHROME_LOCK", str(tmp_path / "chrome.lock"))
    monkeypatch.setenv("CAPBENCH_PACING_DIR", str(tmp_path / "hosts"))
    monkeypatch.setattr(b3_runner, "require_effort", lambda *_: None)
    monkeypatch.setattr("evals.capability.b3_locks.PAUSE", 0)
    key = tmp_path / "tavily.key"
    key.write_text(KEY, encoding="utf-8")
    monkeypatch.setenv("CAPBENCH_TAVILY_KEY_FILE", str(key))
    task = BenchTask("R1-90", "R1", "q", 90, 90)
    job = Job(task, tmp_path, tmp_path / "home", PINS, tmp_path / "batch", tmp_path, 1)
    (tmp_path / "batch").mkdir()
    arms = frozenset({"cc_tavily", "cc_pagesift"})

    def tavily_out(arm: str, *_args: object, **_kwargs: object) -> dict[str, object]:
        if arm == "cc_tavily":
            raise InvalidRun("vendor", "tavily credits", cause="vendor")
        return {"valid": True}

    state = run_task(job, arms=arms, run=lambda *_a: "", measure_fn=tavily_out)
    assert state.blocked == {"tavily"}
    assert [row["arm"] for row in read_jsonl(tmp_path / "batch/runs.jsonl")] == ["cc_pagesift"]
    journal = read_jsonl(tmp_path / "batch/invalid-runs.jsonl")
    assert [(r["arm"], r["cause"]) for r in journal] == [("cc_tavily", "vendor")]

    claude_out = b3_runner.PassState(blocked=frozenset({"cc"}))
    later = run_task(job, arms=arms, run=lambda *_a: "", measure_fn=tavily_out, state=claude_out)
    assert later.blocked == {"cc"}
    assert len(read_jsonl(tmp_path / "batch/invalid-runs.jsonl")) == 1


def test_an_unconfigured_arm_is_skipped_and_never_journaled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAPBENCH_CHROME_LOCK", str(tmp_path / "chrome.lock"))
    monkeypatch.setenv("CAPBENCH_PACING_DIR", str(tmp_path / "hosts"))
    monkeypatch.delenv("CAPBENCH_TAVILY_KEY_FILE", raising=False)
    bare = Pins("m", "low", PINS.image, network=PINS.network, tavily_image=PINS.tavily_image)
    task = BenchTask("R1-90", "R1", "q", 90, 90)
    job = Job(task, tmp_path, tmp_path / "home", bare, tmp_path / "batch", tmp_path, 1)
    (tmp_path / "batch").mkdir()
    called: list[str] = []
    for _ in range(4):
        run_task(
            job,
            arms=frozenset({"cc_tavily", "cc_pagesift"}),
            run=lambda *_a: "",
            measure_fn=lambda arm, *_a, **_k: called.append(arm) or {"valid": True},
        )
    assert called == []
    assert not (tmp_path / "batch/runs.jsonl").exists()
    assert not (tmp_path / "batch/invalid-runs.jsonl").exists()


def test_harness_reason_names_the_error_code_and_no_page_text() -> None:
    page = "# Secret page title\nbody"
    reply = "Tavily API error: Request failed with status code 502" + DOCS
    with pytest.raises(InvalidRun) as raised:
        _claude("cc_tavily", _tavily(page, reply), "Read x.")
    assert raised.value.reason == "cc_tavily harness error: proxy [status code 502]"


# --- pin-rivals.json: the rival image IDs never touch pin.json --------------------------------


@posix_modes
def test_rival_pin_leaves_the_grading_digest_and_pin_json_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = {
        "codex_model": "m",
        "codex_effort": "low",
        "image": "sha256:" + "c" * 64,
        "wigolo_image": "sha256:" + "a" * 64,
        "playwright_image": "sha256:" + "b" * 64,
    }
    path = tmp_path / "pin.json"
    path.write_text(json.dumps(pin), encoding="utf-8")  # not pin_images' own formatting, on purpose
    before, digest = path.read_bytes(), file_digest(path)
    tags = {
        "capbench-claude-wigolo:0.3.6": pin["wigolo_image"],
        "capbench-claude-playwright:0.0.86": pin["playwright_image"],
        "capbench-claude-tavily:0.2.22": "sha256:" + "d" * 64,
        "capbench-claude-pagesift:1.8.1": "sha256:" + "e" * 64,
    }
    monkeypatch.setattr(container_lease, "local_docker", lambda: None)
    monkeypatch.setattr(container_lease, "docker", lambda *args: tags[args[2]])
    b3_setup.pin_rival_images(tmp_path)
    b3_setup.pin_images(tmp_path)
    # grade.py keys saved votes and grader identities by this digest.
    assert path.read_bytes() == before and file_digest(path) == digest
    assert "pin-rivals" not in Path(grade.__file__).read_text(encoding="utf-8")
    rivals = tmp_path / "pin-rivals.json"
    assert stat.S_IMODE(rivals.stat().st_mode) == 0o600
    assert json.loads(rivals.read_text(encoding="utf-8")) == {
        "tavily_image": tags["capbench-claude-tavily:0.2.22"],
        "pagesift_image": tags["capbench-claude-pagesift:1.8.1"],
    }
    pins = load_pins(tmp_path)
    assert (pins.tavily_image, pins.pagesift_image) == tuple(
        json.loads(rivals.read_text(encoding="utf-8")).values()
    )
    assert pins.wigolo_image == pin["wigolo_image"]


def test_rival_images_come_only_from_their_own_file(tmp_path: Path) -> None:
    pin = {"codex_model": "m", "codex_effort": "low", "image": "sha256:" + "c" * 64}
    (tmp_path / "pin.json").write_text(
        json.dumps(pin | {"tavily_image": "sha256:" + "d" * 64}), encoding="utf-8"
    )
    assert load_pins(tmp_path).tavily_image == ""
    (tmp_path / "pin-rivals.json").write_text(
        json.dumps({"other_image": "sha256:" + "d" * 64}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="holds only"):
        load_pins(tmp_path)
