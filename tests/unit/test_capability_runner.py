import json
import os
from dataclasses import replace
from pathlib import Path

import evals.capability.isolation as isolated
import pytest
from evals.capability import runtime
from evals.capability.commands import ARMS, Pins, command
from evals.capability.container_lease import LABEL
from evals.capability.inventory import MANIFEST, READER_NAME, assert_catalog, codex_catalog
from evals.capability.isolation import SONNET, Session
from evals.capability.pilot import projection
from evals.capability.runner import pending, plan, reserve
from evals.capability.runtime import guarded_cwd
from evals.capability.steps import REQUEST_CAP
from evals.capability.tasks import Task
from evals.capability.telemetry import claude

from tests.support.platform import posix_only

PINS = Pins("example-model", "low", "sha256:" + "f" * 64)


@pytest.mark.parametrize(
    ("arm", "vendor", "mode"),
    [
        ("cx_builtin", "gpt", "live"),
        ("cx_builtin", "gpt", "cached"),
        ("cc_builtin", "claude", "live"),
        ("cc_shell", "docker", "live"),
    ],
)
def test_baseline_session_paths_are_neutral(tmp_path, monkeypatch, arm, vendor, mode):
    bench = tmp_path / ".hearth-bench"
    monkeypatch.setattr(isolated, "BENCH", bench)
    monkeypatch.setattr(isolated, "OWNER", tmp_path)
    auth = tmp_path / ".codex/auth.json"
    auth.parent.mkdir()
    auth.write_text(
        json.dumps({"auth_mode": "chatgpt", "tokens": {"refresh_token": "fixture"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fixture")
    monkeypatch.setattr(
        runtime.subprocess, "check_output", lambda *a, **kw: "unix:///tmp/test.sock"
    )

    with isolated.session(vendor) as s:
        env = runtime.env_for(s, arm)
        argv = command(arm, bench / "runtime", bench / "reader", replace(PINS, mode=mode), "read")
        # Docker consumes the lease label key before starting Claude. Check its value too.
        paths = [arg.removeprefix(f"{LABEL}=") for arg in argv]
        paths.extend(v for k, v in env.items() if k != "CLAUDE_CODE_OAUTH_TOKEN")
        paths.extend([str(s.cwd), str(Path(env["HOME"]).resolve())])
        if vendor == "gpt":
            # Codex resolves the symlink before listing its skill roots.
            paths.extend(
                [str(Path(env["CODEX_HOME"]).resolve()), str(isolated.login_state(tmp_path))]
            )
        assert not [p for p in paths if READER_NAME.search(p)]


@pytest.mark.parametrize("arm", ARMS)
def test_catalog_rejects_missing_extra_and_contaminated_tools(arm):
    actual = json.loads(MANIFEST.read_text(encoding="utf-8"))[arm]
    model = SONNET if arm.startswith("cc") else PINS.model
    assert_catalog(arm, actual, "neutral", model=model, expected=model)
    for inventory in ([*actual["tools"], "extra"], actual["tools"][1:]):
        with pytest.raises(ValueError, match="inventory"):
            assert_catalog(
                arm, {**actual, "tools": inventory}, "neutral", model=model, expected=model
            )
    if "hearth" not in arm:
        with pytest.raises(ValueError, match="baseline"):
            assert_catalog(arm, actual, "HEARTH", model=model, expected=model)


def test_raw_codex_registry_includes_deferred_servers_and_nested_tools():
    req = {
        "input": [
            {
                "type": "additional_tools",
                "tools": [
                    {
                        "type": "namespace",
                        "name": "functions",
                        "tools": [
                            {"name": "exec", "description": "### `web__run`\n### `exec_command`"}
                        ],
                    }
                ],
            },
            {
                "role": "developer",
                "content": [{"text": "Deferred tool namespaces:\n- mcp__example: docs"}],
            },
        ]
    }
    inventory = codex_catalog(req)
    assert inventory == {
        "skills": [],
        "servers": ["mcp__example"],
        "tools": ["exec_command", "functions.exec", "web__run"],
    }


def test_argv_keeps_question_single_and_docker_secret_out_of_command(tmp_path):
    q = "Read https://page.example.invalid/ and reply with its title."
    for arm in ARMS:
        argv = command(arm, tmp_path, tmp_path, PINS, q)
        assert argv[-1] == q
        if arm == "cc_shell":
            assert PINS.image in argv and "-v" not in argv and "--env" not in argv
        elif arm.startswith("cx"):
            assert "apps" in argv and "shell_tool" in argv
    with pytest.raises(ValueError, match="pin"):
        command("cc_shell", tmp_path, tmp_path, Pins("x", "low", "tag"), q)


def test_run_requires_empty_directory(tmp_path):
    (tmp_path / "gold").write_text("invented", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        guarded_cwd(tmp_path)


def test_fresh_reservation_rejects_reuse_and_config_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(isolated, "BENCH", tmp_path)
    batch = tmp_path / "pass"
    reserve(batch, {"seed": "fixture"}, False)
    with pytest.raises(FileExistsError):
        reserve(batch, {"seed": "fixture"}, False)
    (batch / "cc_hearth/config.toml").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="configuration changed"):
        reserve(batch, {"seed": "fixture"}, True)


def test_claude_counts_every_model_and_marks_binary_size_unknown():
    events = [
        {
            "type": "assistant",
            "timestamp": "2026-01-01T00:00:00Z",
            "message": {"content": [{"type": "tool_use", "id": "a", "name": "Read", "input": {}}]},
        },
        {
            "type": "user",
            "timestamp": "2026-01-01T00:00:01Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "a",
                        "content": [{"type": "document", "data": "abc"}],
                    }
                ]
            },
        },
        {
            "type": "result",
            "modelUsage": {"writer": {"inputTokens": 5}, "reader": {"inputTokens": 75}},
            "subtype": "error_max_turns",
            "is_error": True,
        },
    ]
    result = claude(events)
    assert result["budget_hit"] and result["total_tokens"] == 80
    assert result["calls"][0]["characters"] is None and result["calls"][0]["seconds"] == 1


def test_pilot_requires_all_pairs_and_exact_two_win_margin():
    rows = ["A1", "A1", "A2", *(f"B{i}" for i in range(1, 8)), "C1", "C2"]
    records = [
        {
            "id": str(i),
            "row": r,
            "arm": a,
            "pass": 1,
            "valid": True,
            "outcome": "CORRECT" if a == "cx_cached" and i < 2 else "WRONG",
            "seconds": 1.0,
        }
        for i, r in enumerate(rows)
        for a in (*ARMS, "cx_cached")
    ]
    for r in records:
        r["seconds"] = 10 if r["row"].startswith("A") else 100
    result = projection(records)
    assert result["search_mode"] == "cached"
    assert result["scored_arms"]["cc_hearth"]["seconds"]["projection"] == 11000
    records[5]["outcome"] = "WRONG"
    assert projection(records)["search_mode"] == "live"
    with pytest.raises(ValueError):
        projection(records[:-1])


def test_codex_hearth_has_no_built_in_search_and_builtin_uses_the_pinned_mode(tmp_path):
    for mode in ("live", "cached"):
        pins = replace(PINS, mode=mode)
        expected = {"cx_builtin": f'web_search="{mode}"', "cx_hearth": 'web_search="disabled"'}
        for arm, setting in expected.items():
            argv = command(arm, tmp_path, tmp_path, pins, "question")
            assert [a for a in argv if a.startswith("web_search=")] == [setting]
            assert argv[argv.index(setting) - 1] == "-c"


def test_every_arm_has_the_protocol_wall_turn_and_request_budgets(tmp_path):
    assert runtime.WALL_SECONDS == 300 and REQUEST_CAP == 25
    for arm in ARMS:
        argv = command(arm, tmp_path, tmp_path, PINS, "question")
        if arm.startswith("cc"):
            assert argv[argv.index("--max-turns") + 1] == "25"
        else:
            assert "--max-turns" not in argv


@posix_only
@pytest.mark.parametrize("arm", ["cc_builtin", "cx_hearth"])
def test_each_host_client_is_stopped_at_the_wall_budget(tmp_path, monkeypatch, arm):
    # The command here is always sleep. Only the client family changes the launch environment.
    monkeypatch.setattr(runtime, "WALL_SECONDS", 0.5)
    (tmp_path / "work").mkdir()
    s = Session(tmp_path, tmp_path / "work", tmp_path, {"PATH": os.environ["PATH"]})
    _, _, seconds, capped, _ = runtime.invoke(["sleep", "30"], s, arm)
    assert capped and seconds < 10


def test_held_arms_keep_their_pairs_for_later_and_the_rest_run_in_order() -> None:
    tasks = [
        Task.model_validate(
            {
                "id": f"A1-0{n}",
                "row": "A1",
                "url": "https://quarry.example.test/doc",
                "question": "Which tree was recorded?",
                "gold": "birch",
                "locator": "char 0",
                "valid_as_of": "2024-01-01",
            }
        )
        for n in (1, 2, 3)
    ]
    picks = plan(tasks, 1)
    done = [{"id": t.id, "arm": a} for t, a in picks[:2]]
    held = frozenset({"cx_builtin", "cx_hearth"})
    left = pending(picks, done, None, held)
    expected = [(t.id, a) for t, a in picks[2:] if a not in held]
    assert [(t.id, a) for t, a in left] == expected
    assert {a for _, a in left} == {"cc_builtin", "cc_hearth", "cc_shell"}
    later = pending(picks, done, None)
    assert [(t.id, a) for t, a in later] == [(t.id, a) for t, a in picks[2:]]
    assert {t.id for t, _ in pending(picks, done, 1, held)} == {"A1-01"}
