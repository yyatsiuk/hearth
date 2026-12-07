"""Run a pinned CLI in a clean directory and retain only authenticated, isolated evidence."""

import asyncio
import json
import os
import signal
import subprocess
import time
from pathlib import Path

from evals.capability import telemetry
from evals.capability.client_lifetime import guarded
from evals.capability.commands import CC, CX, Pins, command, server, settings
from evals.capability.invalid import InvalidRun, check_vendor
from evals.capability.inventory import MANIFEST, Data, assert_catalog, mcp_inventory
from evals.capability.isolation import (
    CLAUDE,
    CODEX,
    OPUS,
    OWNER,
    REPO,
    SONNET,
    Session,
    session,
    subscription,
)
from evals.capability.steps import REQUEST_CAP, request_steps


def guarded_cwd(cwd: Path) -> None:
    if any(cwd.iterdir()) or cwd.is_relative_to(OWNER / "src") or cwd.is_relative_to(REPO):
        raise InvalidRun("cwd", "agent must start in a new empty folder outside the source tree")


def env_for(s: Session, arm: str) -> dict[str, str]:
    env = dict(s.env)
    if arm.startswith("cx"):
        env["CODEX_ROLLOUT_TRACE_ROOT"] = str(s.root / "trace")
    if arm == "cc_shell":
        endpoint = subprocess.check_output(
            ["docker", "context", "inspect", "--format", '{{(index .Endpoints "docker").Host}}'],  # noqa: S607
            text=True,
        ).strip()
        if not endpoint.startswith("unix://"):
            raise ValueError("the shell benchmark needs a local Docker socket")
        env["DOCKER_HOST"] = endpoint
    return env


def limit_reached(trace: Path) -> bool:
    for path in trace.glob("*/trace.jsonl"):
        if path.read_bytes().count(b'"inference_started"') > REQUEST_CAP:
            total, exempt = request_steps(path)
            if total - exempt > REQUEST_CAP:
                return True
    return False


def invoke(
    argv: list[str],
    s: Session,
    arm: str,
    *,
    prompt_input: bytes | None = None,
    batch: Path | None = None,
) -> tuple[str, str, float, bool, int]:
    guarded_cwd(s.cwd)
    shell = arm == "cc_shell"
    if shell:
        argv = [*argv[:2], "--cidfile", str(s.root / "cid"), *argv[2:]]
    env = env_for(s, arm)
    secret = subscription() if shell else env.get("CLAUDE_CODE_OAUTH_TOKEN", "")
    start = time.monotonic()
    capped = False
    with (
        guarded(argv, batch) as (safe_argv, descriptors),
        subprocess.Popen(  # noqa: S603
            safe_argv,
            pass_fds=descriptors,
            stdin=subprocess.PIPE if shell or prompt_input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=s.cwd,
            env=env,
            start_new_session=True,
        ) as proc,
    ):
        incoming = (secret + "\n").encode() if shell else prompt_input
        try:
            while True:
                try:
                    out, err = proc.communicate(input=incoming, timeout=0.4)
                    break
                except subprocess.TimeoutExpired:
                    incoming = None
                    if time.monotonic() - start >= 300 or limit_reached(s.root / "trace"):
                        capped = True
                        os.killpg(proc.pid, signal.SIGKILL)
                        out, err = proc.communicate()
                        break
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            cid = s.root / "cid"
            if shell and cid.is_file():
                subprocess.run(  # noqa: S603
                    ["docker", "rm", "-f", cid.read_text().strip()],  # noqa: S607
                    capture_output=True,
                    env=env,
                    check=False,
                )
    text, errors = out.decode(errors="replace"), err.decode(errors="replace")
    if secret and (secret in text or secret in errors):
        raise InvalidRun("credential", "credential appeared in client output; run discarded")
    return text, errors, time.monotonic() - start, capped, proc.returncode


def parse_lines(raw: str) -> list[Data]:
    return [json.loads(line) for line in raw.splitlines() if line.strip()]


def _no_tools(vendor: str, prompt: str, runtime: Path) -> str:
    spec = load_pins(runtime)
    if vendor not in {"gpt", "claude", "opus"}:
        raise ValueError("unknown no-tool vendor")
    claude = vendor != "gpt"
    arm = "cc_none" if claude else "cx_none"
    with session("claude" if vendor == "opus" else vendor) as s:
        if claude:
            argv = [
                str(CLAUDE),
                *(OPUS if arg == SONNET and vendor == "opus" else arg for arg in CC),
                "--restricted",
                "--tools",
                "",
                "--permission-mode",
                "dontAsk",
                "--mcp-config",
                '{"mcpServers":{}}',
            ]
        else:
            argv = [
                str(CODEX),
                *CX,
                "-m",
                spec.model,
                *settings("model_reasoning_effort", spec.effort),
                *settings("web_search", "disabled"),
                "--",
                "-",
            ]
        started = time.monotonic()
        data: Data = {}
        disposition = "unverified"
        try:
            raw, _, _, capped, code = invoke(
                argv, s, arm, prompt_input=("Use no tools.\n" + prompt).encode()
            )
            events = parse_lines(raw)
            check_vendor(vendor, events, code, capped)
            data = telemetry.claude(events) if claude else telemetry.codex(events, s.root / "trace")
            validate_no_tools(data, vendor, spec)
            if code or capped or data["call_failed"] or not data["answer"]:
                raise InvalidRun("no-tools", "no-tool invocation failed or returned no answer")
            disposition = "accepted"
            return str(data["answer"])
        finally:
            usage = {
                "vendor": vendor,
                "disposition": disposition,
                "seconds": time.monotonic() - started,
                "total_tokens": data.get("total_tokens"),
                "cost_usd": data.get("cost_usd"),
            }
            with (runtime / "no-tool-usage.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(usage) + "\n")


def no_tools(vendor: str, prompt: str, runtime: Path) -> str:
    try:
        return _no_tools(vendor, prompt, runtime)
    except InvalidRun:
        raise
    except (
        OSError,
        ValueError,
        RuntimeError,
        KeyError,
        subprocess.SubprocessError,
        ExceptionGroup,
    ) as exc:
        # Parse and client exceptions can contain model text or credentials.
        raise InvalidRun("no-tools", f"no-tool check failed ({type(exc).__name__})") from None


def validate_no_tools(data: Data, vendor: str, spec: Pins) -> None:
    manifests = json.loads(MANIFEST.read_bytes())
    base = manifests["cc_builtin" if vendor != "gpt" else "cx_builtin"]
    expected = {
        **base,
        "tools": [] if vendor != "gpt" else [tool for tool in base["tools"] if tool != "web__run"],
    }
    if (
        data["catalog"] != expected
        or data["calls"]
        or data.get("code_cells")
        or data.get("orchestration")
    ):
        raise InvalidRun("isolation", "unexpected no-tool catalog or non-zero tool calls")
    if data["model"] != {"claude": SONNET, "opus": OPUS, "gpt": spec.model}[vendor]:
        raise InvalidRun("model", "no-tool model changed")
    if vendor == "gpt" and data.get("effort") != spec.effort:
        raise InvalidRun("effort", "no-tool Codex effort changed")


def load_pins(runtime: Path) -> Pins:
    pin = json.loads((runtime / "pin.json").read_bytes())
    return Pins(pin["codex_model"], pin["codex_effort"], pin["image"], pin.get("mode", "live"))


def measure(arm: str, runtime: Path, hh: Path, pins: Pins, prompt: str, path: Path) -> Data:
    vendor = "docker" if arm == "cc_shell" else "gpt" if arm.startswith("cx") else "claude"
    with session(vendor) as s:
        argv = command(arm, runtime, hh, pins, prompt)
        if (arm.startswith("cc_") and arm != "cc_shell" and argv[0] != str(CLAUDE)) or (
            vendor == "gpt" and argv[0] != str(CODEX)
        ):
            raise InvalidRun("executable", "wrong executable")
        if arm == "cx_hearth":
            try:
                asyncio.run(mcp_inventory(server(runtime, hh), env_for(s, arm)))
            except (ExceptionGroup, TimeoutError, OSError, ValueError, RuntimeError) as exc:
                raise InvalidRun(
                    "MCP inventory", f"MCP initialization failed ({type(exc).__name__})"
                ) from None
        raw, _, seconds, cap, code = invoke(argv, s, arm, batch=path.parent.parent)
        events = parse_lines(raw)
        budget = cap or any(e.get("subtype") == "error_max_turns" for e in events)
        check_vendor(vendor, events, code, budget)
        data = (
            telemetry.codex(events, s.root / "trace")
            if vendor == "gpt"
            else telemetry.claude(events)
        )
        if vendor == "gpt":
            budget |= data["turns"] > REQUEST_CAP
        if data["call_failed"] and not budget:
            raise InvalidRun("vendor", "missing successful client result")
        actual_model = data["model"]
        expected_cwd = "/work" if arm == "cc_shell" else str(s.cwd)
        if data.pop("cwd", None) != expected_cwd:
            raise InvalidRun("cwd", "client initialization reports a different working directory")
        assert_catalog(
            arm,
            data["catalog"],
            "\n".join([data.pop("init_context", ""), *(c["tool"] for c in data["calls"])]),
            model=actual_model,
            expected=pins.model if vendor == "gpt" else SONNET,
        )
        if vendor == "gpt" and data.get("effort") != pins.effort:
            raise InvalidRun("effort", "Codex inference effort differs from its pin")
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        nested = data.pop("private_tool_results", [])
        contents = raw.rstrip() + "\n" + "".join(json.dumps(e) + "\n" for e in nested)
        if vendor == "gpt":
            tokens = json.loads((s.home / ".codex/auth.json").read_bytes()).get("tokens", {})
            if any(t and t in contents for t in tokens.values() if isinstance(t, str)):
                raise InvalidRun("credential", "credential in client output; run discarded")
        path.write_text(contents, encoding="utf-8")
        path.chmod(0o600)
        return {
            **data,
            "valid": True,
            "call_failed": False,
            "budget_hit": budget,
            "seconds": round(seconds, 3),
            "transcript_path": str(path),
        }
